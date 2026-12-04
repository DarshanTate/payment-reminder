"""Runnable local reference implementation. Production architecture: DESIGN.md."""
import asyncio
import logging
import calendar
import hashlib
import json
import os
import re
import sqlite3
import psycopg
from psycopg_pool import PoolTimeout
from database import transaction, postgres
from auth import user, init_auth, install as install_auth
import time
import uuid
from contextlib import contextmanager, asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response, Request
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

UTC = timezone.utc
DB = os.getenv('REMINDER_DB', 'reminders.db')

def now():
    return datetime.now(UTC)

def stamp(dt):
    return dt.astimezone(UTC).isoformat()

def init_db():
    with transaction() as db:
        db.lock('schema-v2')
        init_auth(db)
        db.executescript('''
        CREATE TABLE IF NOT EXISTS worker_health (id TEXT PRIMARY KEY, last_ok TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS reminders (
          id TEXT PRIMARY KEY, user_id TEXT NOT NULL, body TEXT NOT NULL,
          version INTEGER NOT NULL, next_at TEXT NOT NULL, period TEXT NOT NULL,
          active INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS due_idx ON reminders(next_at) WHERE active=1 AND deleted=0;
        CREATE INDEX IF NOT EXISTS owner_idx ON reminders(user_id,id);
        CREATE TABLE IF NOT EXISTS jobs (
          id TEXT PRIMARY KEY, reminder_id TEXT NOT NULL REFERENCES reminders(id),
          period TEXT NOT NULL, version INTEGER NOT NULL, status TEXT NOT NULL,
          attempts INTEGER NOT NULL DEFAULT 0, available_at TEXT NOT NULL,
          error TEXT, UNIQUE(reminder_id,period));
        CREATE INDEX IF NOT EXISTS ready_idx ON jobs(status,available_at);
        CREATE TABLE IF NOT EXISTS inbox (
          id TEXT PRIMARY KEY, user_id TEXT NOT NULL, reminder_id TEXT NOT NULL,
          period TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS inbox_owner_idx ON inbox(user_id,created_at);
        CREATE TABLE IF NOT EXISTS payments (
          reminder_id TEXT NOT NULL REFERENCES reminders(id), period TEXT NOT NULL,
          paid_at TEXT NOT NULL, PRIMARY KEY(reminder_id,period));
        CREATE TABLE IF NOT EXISTS requests (
          user_id TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL,
          response TEXT NOT NULL, PRIMARY KEY(user_id,key));
        ''')

class Reminder(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=80)
    category: Literal['cook','cleaner','driver','dog_walker','rent','electricity']
    amount_minor: int | None = Field(default=None, ge=0, le=100_000_000_000, strict=True)
    currency: Literal['INR'] = 'INR'
    due_day: int = Field(ge=1, le=31, strict=True)
    local_time: str = '09:00'
    timezone: str = 'Asia/Kolkata'
    days_before: int = Field(default=0, ge=0, le=7, strict=True)
    active: bool = True

    @field_validator('local_time')
    @classmethod
    def valid_time(cls, value):
        if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value):
            raise ValueError('Use HH:MM, 00:00 to 23:59')
        return value

    @field_validator('timezone')
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError('Use a valid IANA timezone')
        return value

def occurrence(body, year, month):
    """Clamp to month end; first DST fold; move missing times forward by gap."""
    zone = ZoneInfo(body['timezone'])
    day = min(body['due_day'], calendar.monthrange(year, month)[1])
    hour, minute = map(int, body['local_time'].split(':'))
    local = datetime(year, month, day, hour, minute) - timedelta(days=body['days_before'])
    aware = local.replace(tzinfo=zone, fold=0)
    return aware.astimezone(UTC)

def next_occurrence(body, after):
    local = after.astimezone(ZoneInfo(body['timezone']))
    for offset in range(15):
        index = local.year * 12 + local.month - 1 + offset
        year, month0 = divmod(index, 12)
        at = occurrence(body, year, month0 + 1)
        if at > after:
            return stamp(at), f'{year:04d}-{month0+1:02d}'
    raise RuntimeError('No future monthly occurrence')

def view(row):
    return dict(id=row['id'], **json.loads(row['body']), version=row['version'],
                next_reminder_at=row['next_at'] if row['active'] else None,
                next_period=row['period'] if row['active'] else None)

def owned(db, rid, user):
    row = db.execute('SELECT * FROM reminders WHERE id=? AND user_id=? AND deleted=0' + (' FOR UPDATE' if db.pg else ''), (rid,user)).fetchone()
    if row is None:
        raise HTTPException(404, 'Reminder not found')
    return row

def create(body, user, key, at=None):
    payload = body.model_dump()
    encoded = json.dumps(payload, sort_keys=True)
    digest = hashlib.sha256(encoded.encode()).hexdigest()
    with transaction() as db:
        db.lock('create:' + user)
        previous = db.execute('SELECT * FROM requests WHERE user_id=? AND key=?',(user,key)).fetchone()
        if previous:
            if previous['digest'] != digest:
                raise HTTPException(409,'Idempotency key reused with a different body')
            return json.loads(previous['response'])
        count = db.execute('SELECT COUNT(*) AS total FROM reminders WHERE user_id=? AND deleted=0',(user,)).fetchone()['total']
        if count >= 100:
            raise HTTPException(422, 'Limit of 100 active or paused reminders per account')
        next_at, period = next_occurrence(payload, at or now())
        rid = str(uuid.uuid4())
        db.execute('INSERT INTO reminders VALUES (?,?,?,?,?,?,?,0)',
                   (rid,user,encoded,1,next_at,period,int(payload['active'])))
        result = view(owned(db,rid,user))
        db.execute('INSERT INTO requests VALUES (?,?,?,?)',(user,key,digest,json.dumps(result)))
        return result

def schedule(at=None, batch=500):
    at = at or now()
    queued = 0
    with transaction() as db:
        rows = db.execute('SELECT * FROM reminders WHERE active=1 AND deleted=0 AND next_at<=? ORDER BY next_at LIMIT ?' + (' FOR UPDATE SKIP LOCKED' if db.pg else ''),
                          (stamp(at),batch)).fetchall()
        for row in rows:
            paid = db.execute('SELECT 1 FROM payments WHERE reminder_id=? AND period=?',(row['id'],row['period'])).fetchone()
            # Only replay reminders <=24h late; older occurrences are skipped, not flooded.
            if not paid and datetime.fromisoformat(row['next_at']) >= at - timedelta(hours=24):
                job_id = f"{row['id']}:{row['period']}"
                cursor = db.execute("INSERT OR IGNORE INTO jobs VALUES (?,?,?,?,'pending',0,?,NULL)",
                                    (job_id,row['id'],row['period'],row['version'],stamp(at)))
                queued += cursor.rowcount
            next_at, period = next_occurrence(json.loads(row['body']),at)
            db.execute('UPDATE reminders SET next_at=?,period=? WHERE id=?',(next_at,period,row['id']))
    return queued

def deliver(at=None, fail=False, batch=100):
    """Local inbox provider is transactional; external provider needs leases + idempotency."""
    at = at or now()
    delivered = 0
    with transaction() as db:
        jobs = db.execute(("SELECT j.* FROM jobs j JOIN reminders r ON r.id=j.reminder_id WHERE j.status='pending' AND j.available_at<=? ORDER BY j.available_at LIMIT ? FOR UPDATE OF r,j SKIP LOCKED" if db.pg else "SELECT * FROM jobs WHERE status='pending' AND available_at<=? ORDER BY available_at LIMIT ?"),
                          (stamp(at),batch)).fetchall()
        for job in jobs:
            row = db.execute('SELECT * FROM reminders WHERE id=?',(job['reminder_id'],)).fetchone()
            paid = db.execute('SELECT 1 FROM payments WHERE reminder_id=? AND period=?',(job['reminder_id'],job['period'])).fetchone()
            if row['deleted'] or not row['active'] or row['version'] != job['version'] or paid:
                db.execute("UPDATE jobs SET status='cancelled' WHERE id=?",(job['id'],))
                continue
            attempt = job['attempts'] + 1
            if fail:
                status = 'dead' if attempt >= 5 else 'pending'
                retry = stamp(at + timedelta(seconds=min(3600, 30 * 2 ** (attempt-1))))
                db.execute('UPDATE jobs SET status=?,attempts=?,available_at=?,error=? WHERE id=?',
                           (status,attempt,retry,'Simulated transient provider failure',job['id']))
                continue
            body = json.loads(row['body'])
            message = f"Reminder: {body['title']} payment for {job['period']}"
            if body['amount_minor'] is not None:
                message += f" — INR {body['amount_minor']/100:.2f}"
            db.execute('INSERT OR IGNORE INTO inbox VALUES (?,?,?,?,?,?)',
                       (job['id'],row['user_id'],row['id'],job['period'],message,stamp(at)))
            db.execute("UPDATE jobs SET status='sent',attempts=?,error=NULL WHERE id=?",(attempt,job['id']))
            delivered += 1
    return delivered

def tick():
    result = {'queued':schedule(), 'delivered':deliver()}
    with transaction() as db:
        db.lock('worker-health')
        db.execute("DELETE FROM worker_health WHERE id='scheduler'")
        db.execute("INSERT INTO worker_health VALUES ('scheduler',?)",(stamp(now()),))
        # Small prototype retention tasks. Move cleanup to bounded maintenance jobs at scale.
        db.execute('DELETE FROM sessions WHERE expires_at<?',(stamp(now()),))
        db.execute('DELETE FROM auth_limits WHERE window_start<?',(int(time.time())-86400,))
    return result

async def scheduler_loop():
    while True:
        try:
            await asyncio.to_thread(tick)
        except Exception:
            logging.exception('Reminder worker failed; will retry')
        await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(application):
    if os.getenv('APP_ENV') == 'production':
        if not postgres() or not os.getenv('PUBLIC_ORIGIN','').startswith('https://'):
            raise RuntimeError('Hosted mode requires PostgreSQL and an HTTPS PUBLIC_ORIGIN')
    init_db()
    worker = asyncio.create_task(scheduler_loop()) if os.getenv('RUN_SCHEDULER', '1') == '1' else None
    try:
        yield
    finally:
        if worker:
            worker.cancel()
            try:
                await worker
            except asyncio.CancelledError:
                pass


app = FastAPI(title='Monthly Payment Reminders — demo',version='2.0.0',lifespan=lifespan)
install_auth(app)
STATIC = Path(__file__).resolve().parent / 'static'
app.mount('/static', StaticFiles(directory=STATIC), name='static')

@app.middleware('http')
async def security_headers(request: Request, call_next):
    if request.method in {'POST','PUT','PATCH','DELETE'}:
        origin=request.headers.get('origin')
        expected=os.getenv('PUBLIC_ORIGIN') or str(request.base_url).rstrip('/')
        if (origin and origin.rstrip('/') != expected.rstrip('/')) or request.headers.get('sec-fetch-site') == 'cross-site':
            return JSONResponse(status_code=403,content={'detail':'Cross-origin writes are not allowed'})
        if int(request.headers.get('content-length','0') or '0') > 16384:
            return JSONResponse(status_code=413,content={'detail':'Request body too large'})
    response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Referrer-Policy']='same-origin'
    response.headers['X-Frame-Options']='DENY'
    if request.url.path.startswith('/v1/'):
        response.headers['Cache-Control']='no-store'
    if request.url.path == '/':
        response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    return response

@app.get('/', include_in_schema=False)
def dashboard():
    return FileResponse(STATIC / 'index.html')

@app.exception_handler(PoolTimeout)
@app.exception_handler(psycopg.OperationalError)
@app.exception_handler(sqlite3.OperationalError)
async def database_error(request, exc):
    return JSONResponse(status_code=503,content={'detail':'Database unavailable; retry shortly'},headers={'Retry-After':'1'})

@app.get('/health')
def health():
    with transaction() as db:
        db.execute('SELECT 1')
    return {'status':'ok','database':'postgresql' if postgres() else 'sqlite-local'}

@app.post('/v1/reminders',status_code=201)
def post_reminder(body: Reminder, idempotency_key: str = Header(min_length=1,max_length=128), uid=Depends(user)):
    return create(body,uid,idempotency_key)

@app.get('/v1/reminders')
def list_reminders(after: str = '', limit: int = Query(default=20,ge=1,le=100), uid=Depends(user)):
    with transaction() as db:
        rows = db.execute('SELECT * FROM reminders WHERE user_id=? AND deleted=0 AND id>? ORDER BY id LIMIT ?',
                          (uid,after,limit+1)).fetchall()
        return {'items':[view(r) for r in rows[:limit]],'next_cursor':rows[limit-1]['id'] if len(rows)>limit else None}

@app.get('/v1/reminders/{rid}')
def get_reminder(rid: str, uid=Depends(user)):
    with transaction() as db:
        return view(owned(db,rid,uid))

@app.put('/v1/reminders/{rid}')
def put_reminder(rid: str, body: Reminder, if_match: int = Header(ge=1), uid=Depends(user)):
    with transaction() as db:
        row = owned(db,rid,uid)
        if row['version'] != if_match:
            raise HTTPException(409,'Stale version; reload before editing')
        payload = body.model_dump()
        at, period = next_occurrence(payload,now())
        db.execute('UPDATE reminders SET body=?,version=version+1,next_at=?,period=?,active=? WHERE id=?',
                   (json.dumps(payload),at,period,int(body.active),rid))
        db.execute("UPDATE jobs SET status='cancelled' WHERE reminder_id=? AND status='pending'",(rid,))
        # Remove cancelled records for the new upcoming period, allowing its new version to run.
        db.execute("DELETE FROM jobs WHERE reminder_id=? AND period=? AND status='cancelled'",(rid,period))
        return view(owned(db,rid,uid))

@app.delete('/v1/reminders/{rid}',status_code=204)
def delete_reminder(rid: str, if_match: int = Header(ge=1), uid=Depends(user)):
    with transaction() as db:
        row = owned(db,rid,uid)
        if row['version'] != if_match:
            raise HTTPException(409,'Stale version; reload before deleting')
        db.execute('UPDATE reminders SET deleted=1,active=0,version=version+1 WHERE id=?',(rid,))
        db.execute("UPDATE jobs SET status='cancelled' WHERE reminder_id=? AND status='pending'",(rid,))
    return Response(status_code=204)

@app.put('/v1/reminders/{rid}/payments/{period}')
def mark_paid(rid: str, period: str, uid=Depends(user)):
    if not re.fullmatch(r'20\d{2}-(0[1-9]|1[0-2])',period):
        raise HTTPException(422,'Period must be YYYY-MM (2000–2099)')
    with transaction() as db:
        owned(db,rid,uid)
        db.execute('INSERT OR IGNORE INTO payments VALUES (?,?,?)',(rid,period,stamp(now())))
        db.execute("UPDATE jobs SET status='cancelled' WHERE reminder_id=? AND period=? AND status='pending'",(rid,period))
    return {'period':period,'status':'paid','source':'user_reported'}

@app.get('/v1/notifications')
def notifications(limit: int = Query(default=50,ge=1,le=100), uid=Depends(user)):
    with transaction() as db:
        return {'items':[dict(r) for r in db.execute('SELECT * FROM inbox WHERE user_id=? ORDER BY created_at DESC LIMIT ?',(uid,limit))]}

@app.get('/v1/status')
def worker_status(uid=Depends(user)):
    with transaction() as db:
        row=db.execute("SELECT last_ok FROM worker_health WHERE id='scheduler'").fetchone()
    age=(now()-datetime.fromisoformat(row['last_ok'])).total_seconds() if row else None
    return {'worker':'healthy' if age is not None and age<30 else 'delayed', 'last_success':row['last_ok'] if row else None}

@app.get('/v1/payments')
def payment_history(period: str = Query(pattern=r'^20\d{2}-(0[1-9]|1[0-2])$'), uid=Depends(user)):
    with transaction() as db:
        rows=db.execute('SELECT p.reminder_id,p.period,p.paid_at FROM payments p JOIN reminders r ON r.id=p.reminder_id WHERE r.user_id=? AND r.deleted=0 AND p.period=?',(uid,period)).fetchall()
    return {'items':[dict(row) for row in rows]}

@app.get('/v1/deliveries')
def delivery_history(limit: int = Query(default=50,ge=1,le=100), uid=Depends(user)):
    with transaction() as db:
        rows=db.execute('SELECT j.id,j.reminder_id,j.period,j.status,j.attempts,j.error FROM jobs j JOIN reminders r ON r.id=j.reminder_id WHERE r.user_id=? ORDER BY j.available_at DESC LIMIT ?',(uid,limit)).fetchall()
    return {'items':[dict(row) for row in rows]}

if __name__ == '__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=['worker','tick','init-db'])
    args=parser.parse_args()
    init_db()
    if args.mode == 'init-db':
        raise SystemExit(0)
    while True:
        try:
            print(tick(),flush=True)
        except Exception:
            logging.exception('Worker transaction failed; retrying on next poll')
            if args.mode == 'tick':
                raise
        if args.mode == 'tick':
            break
        time.sleep(5)
