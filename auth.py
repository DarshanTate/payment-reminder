"""Password accounts with server-side expiring sessions; no browser token storage."""
import hashlib
import hmac
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from database import transaction

COOKIE = 'due_session'

def hash_password(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600_000).hex()

class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=12, max_length=128)
    @field_validator('email')
    @classmethod
    def email_valid(cls, value):
        value = value.strip().lower()
        if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value):
            raise ValueError('Enter a valid email address')
        return value

def init_auth(db):
    db.executescript('''
      CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
        salt TEXT NOT NULL, password_hash TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS sessions (digest TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires_at TEXT NOT NULL);
      CREATE INDEX IF NOT EXISTS sessions_expiry_idx ON sessions(expires_at);
      CREATE TABLE IF NOT EXISTS auth_limits (key TEXT PRIMARY KEY, window_start BIGINT NOT NULL, attempts INTEGER NOT NULL);
    ''')

def user(request: Request):
    # Backward-compatible fixtures only; impossible to enable in hosted mode.
    if os.getenv('ALLOW_DEMO_AUTH') == '1' and os.getenv('APP_ENV') != 'production':
        demo = {'Bearer demo-alice':'alice', 'Bearer demo-bob':'bob'}
        if request.headers.get('authorization') in demo:
            return demo[request.headers['authorization']]
    token = request.cookies.get(COOKIE, '')
    if not token:
        raise HTTPException(401, 'Sign in to continue')
    digest = hashlib.sha256(token.encode()).hexdigest()
    with transaction() as db:
        row = db.execute('SELECT user_id FROM sessions WHERE digest=? AND expires_at>?',
                         (digest, datetime.now(timezone.utc).isoformat())).fetchone()
    if not row:
        raise HTTPException(401, 'Session expired; sign in again')
    return row['user_id']

def throttle(email, request):
    # Account and trusted client IP buckets; bounded attempts before password hashing.
    current = int(time.time())
    address = request.client.host if request.client else 'unknown'
    with transaction() as db:
        for raw, maximum in [(email,10), ('ip:'+address,60)]:
            key=hashlib.sha256(raw.encode()).hexdigest()
            db.lock('auth:'+key)
            row=db.execute('SELECT * FROM auth_limits WHERE key=?',(key,)).fetchone()
            if not row or current-row['window_start']>=600:
                db.execute('DELETE FROM auth_limits WHERE key=?',(key,))
                db.execute('INSERT INTO auth_limits VALUES (?,?,1)',(key,current))
            elif row['attempts']>=maximum:
                raise HTTPException(429,'Too many attempts; try again in 10 minutes',headers={'Retry-After':'600'})
            else:
                db.execute('UPDATE auth_limits SET attempts=attempts+1 WHERE key=?',(key,))

def issue_session(db, uid, response):
    token=secrets.token_urlsafe(32)
    expires=(datetime.now(timezone.utc)+timedelta(days=7)).isoformat()
    db.execute('INSERT INTO sessions VALUES (?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),uid,expires))
    response.set_cookie(COOKIE,token,max_age=7*86400,httponly=True,secure=os.getenv('APP_ENV')=='production',samesite='strict',path='/')

def install(app):
    @app.post('/v1/auth/register',status_code=201)
    def register(body: Credentials, request: Request, response: Response):
        if os.getenv('ALLOW_REGISTRATION','1') != '1':
            raise HTTPException(403,'Registration is closed')
        throttle(body.email,request)
        salt=secrets.token_hex(16)
        password_hash=hash_password(body.password,salt)
        with transaction() as db:
            db.lock('register:'+body.email)
            if db.execute('SELECT id FROM users WHERE email=?',(body.email,)).fetchone():
                raise HTTPException(409,'Account already exists; sign in')
            uid=secrets.token_hex(16)
            db.execute('INSERT INTO users VALUES (?,?,?,?)',(uid,body.email,salt,password_hash))
            issue_session(db,uid,response)
        return {'email':body.email}

    @app.post('/v1/auth/login')
    def login(body: Credentials, request: Request, response: Response):
        throttle(body.email,request)
        with transaction() as db:
            row=db.execute('SELECT * FROM users WHERE email=?',(body.email,)).fetchone()
        salt=row['salt'] if row else '0'*32
        candidate=hash_password(body.password,salt)
        if not row or not hmac.compare_digest(row['password_hash'],candidate):
            raise HTTPException(401,'Invalid email or password')
        with transaction() as db:
            issue_session(db,row['id'],response)
        return {'email':row['email']}

    @app.get('/v1/auth/me')
    def me(request: Request):
        uid=user(request)
        with transaction() as db:
            row=db.execute('SELECT email FROM users WHERE id=?',(uid,)).fetchone()
        return {'email':row['email'] if row else 'Local test account'}

    @app.post('/v1/auth/logout',status_code=204)
    def logout(request: Request, response: Response):
        digest=hashlib.sha256(request.cookies.get(COOKIE,'').encode()).hexdigest()
        with transaction() as db:
            db.execute('DELETE FROM sessions WHERE digest=?',(digest,))
        response.delete_cookie(COOKIE,path='/',secure=os.getenv('APP_ENV')=='production',httponly=True,samesite='strict')
