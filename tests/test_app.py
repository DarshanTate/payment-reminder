import os
import tempfile
import unittest
import time
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from fastapi.testclient import TestClient
import app as s
import database
import uuid
TEST_SCHEMA = "test_" + uuid.uuid4().hex

BASE = {'title':'Cook salary','category':'cook','due_day':5}
AUTH = {'Authorization':'Bearer demo-alice'}

class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'ALLOW_DEMO_AUTH':'1','APP_ENV':'test'})
        self.env.start()
        self.addCleanup(self.env.stop)
        database.DB = os.getenv('TEST_DATABASE_URL') or os.path.join(self.temp.name,'test.db')
        if database.postgres():
            database.SCHEMA = TEST_SCHEMA
            with database.transaction() as db:
                db.execute(f'DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE')
                db.execute(f'CREATE SCHEMA {TEST_SCHEMA}')
        s.init_db()
        self.client = TestClient(s.app)
        self.start = datetime(2026,12,4,tzinfo=s.UTC)
        self.due = datetime(2026,12,5,3,30,tzinfo=s.UTC)
    def tearDown(self):
        self.client.close()
        self.temp.cleanup()
    def create(self, **overrides):
        return s.create(s.Reminder(**(BASE | overrides)),'alice','key',self.start)
    def test_frontend_assets(self):
        for path, marker in [('/', 'Payment reminders'), ('/static/app.js', 'signIn'), ('/static/style.css', ':root')]:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn(marker, response.text)

    def test_embedded_scheduler_delivers(self):
        self.create()
        with patch.object(s, 'now', return_value=self.due), patch.dict(os.environ, {'RUN_SCHEDULER':'1'}):
            with TestClient(s.app) as client:
                for attempt in range(40):
                    items = client.get('/v1/notifications', headers=AUTH).json()['items']
                    if items:
                        break
                    time.sleep(.05)
                self.assertEqual(len(items), 1)

    def test_deployment_requires_postgres_and_origin(self):
        with patch.dict(os.environ, {'APP_ENV':'production','PUBLIC_ORIGIN':''}):
            with self.assertRaises(RuntimeError):
                with TestClient(s.app):
                    pass

    def test_accounts_sessions_logout_and_isolation(self):
        body={'email':'alice@example.com','password':'Long-password-123'}
        response=self.client.post('/v1/auth/register',json=body)
        self.assertEqual(response.status_code,201)
        self.assertIn('HttpOnly',response.headers['set-cookie'])
        self.assertEqual(self.client.get('/v1/auth/me').json()['email'],body['email'])
        created=self.client.post('/v1/reminders',json=BASE,headers={'Idempotency-Key':'account'}).json()
        with TestClient(s.app) as other:
            other.post('/v1/auth/register',json={'email':'bob@example.com','password':'Different-password-123'})
            self.assertEqual(other.get('/v1/reminders/'+created['id']).status_code,404)
        self.client.post('/v1/auth/logout')
        self.assertEqual(self.client.get('/v1/reminders').status_code,401)
        self.assertEqual(self.client.post('/v1/auth/login',json=body).status_code,200)
        self.assertEqual(self.client.get('/v1/reminders/'+created['id']).status_code,200)

    def test_wrong_password_and_rate_limit(self):
        body={'email':'bad@example.com','password':'Wrong-password-123'}
        for _ in range(10):
            self.assertEqual(self.client.post('/v1/auth/login',json=body).status_code,401)
        self.assertEqual(self.client.post('/v1/auth/login',json=body).status_code,429)

    def test_cross_origin_write_rejected(self):
        r=self.client.post('/v1/auth/register',json={'email':'alice@example.com','password':'Long-password-123'},headers={'Origin':'https://evil.example'})
        self.assertEqual(r.status_code,403)

    def test_payment_history_persists_and_is_owned(self):
        rid=self.create()['id']
        self.client.put('/v1/reminders/'+rid+'/payments/2026-12',headers=AUTH)
        self.assertEqual(self.client.get('/v1/payments?period=2026-12',headers=AUTH).json()['items'][0]['reminder_id'],rid)
        self.assertEqual(self.client.get('/v1/payments?period=2026-12',headers={'Authorization':'Bearer demo-bob'}).json()['items'],[])

    def test_delivery_history(self):
        self.create();s.schedule(self.due);s.deliver(self.due)
        self.assertEqual(self.client.get('/v1/deliveries',headers=AUTH).json()['items'][0]['status'],'sent')

    def test_concurrent_duplicate_create(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _:self.create(),range(4)))
        self.assertEqual(len({r['id'] for r in results}),1)

    def test_expired_session(self):
        self.client.post('/v1/auth/register',json={'email':'expired@example.com','password':'Long-password-123'})
        with s.transaction() as db:
            db.execute("UPDATE sessions SET expires_at='2000-01-01T00:00:00+00:00'")
        self.assertEqual(self.client.get('/v1/auth/me').status_code,401)

    def test_month_end_and_leap_year(self):
        b = s.Reminder(**(BASE | {'due_day':31})).model_dump()
        self.assertEqual(s.occurrence(b,2027,2).day,28)
        self.assertEqual(s.occurrence(b,2028,2).day,29)
        self.assertEqual(s.occurrence(b,2027,3).day,31)
    def test_advance_notice_across_month_boundary(self):
        b = s.Reminder(**(BASE | {'due_day':1,'days_before':3})).model_dump()
        at, period = s.next_occurrence(b,datetime(2026,12,27,tzinfo=s.UTC))
        self.assertEqual(period,'2027-01')
        self.assertTrue(at.startswith('2026-12-29T03:30'))
    def test_dst_gap_moves_forward(self):
        b = s.Reminder(**(BASE | {'due_day':8,'local_time':'02:30','timezone':'America/New_York'})).model_dump()
        self.assertEqual(s.stamp(s.occurrence(b,2026,3)),'2026-03-08T07:30:00+00:00')
    def test_dst_fold_uses_first_occurrence(self):
        b = s.Reminder(**(BASE | {'due_day':1,'local_time':'01:30','timezone':'America/New_York'})).model_dump()
        self.assertEqual(s.stamp(s.occurrence(b,2026,11)),'2026-11-01T05:30:00+00:00')
    def test_duplicate_create_and_conflict(self):
        h = AUTH | {'Idempotency-Key':'retry-key'}
        a = self.client.post('/v1/reminders',json=BASE,headers=h)
        b = self.client.post('/v1/reminders',json=BASE,headers=h)
        self.assertEqual(a.status_code,201)
        self.assertEqual(a.json(),b.json())
        self.assertEqual(self.client.post('/v1/reminders',json=BASE | {'title':'changed'},headers=h).status_code,409)
    def test_ownership_and_auth(self):
        rid = self.create()['id']
        url = f'/v1/reminders/{rid}'
        self.assertEqual(self.client.get(url).status_code,401)
        bob = {'Authorization':'Bearer demo-bob','If-Match':'1'}
        self.assertEqual(self.client.get(url,headers=bob).status_code,404)
        self.assertEqual(self.client.put(url,json=BASE,headers=bob).status_code,404)
        self.assertEqual(self.client.delete(url,headers=bob).status_code,404)
        self.assertEqual(self.client.put(url+'/payments/2026-12',headers=bob).status_code,404)
    def test_validation(self):
        for patch in [{'due_day':0},{'due_day':32},{'due_day':True},{'timezone':'invalid/zone'},
                      {'local_time':'24:00'},{'amount_minor':-1},{'amount_minor':1.5},
                      {'days_before':8},{'title':' '},{'category':'other'},{'extra':'bad'}]:
            with self.subTest(patch=patch):
                r = self.client.post('/v1/reminders',json=BASE | patch,headers=AUTH | {'Idempotency-Key':'validation'})
                self.assertEqual(r.status_code,422)
    def test_no_early_send_and_single_send(self):
        self.create()
        self.assertEqual(s.schedule(self.due-timedelta(seconds=1)),0)
        self.assertEqual(s.schedule(self.due),1)
        self.assertEqual(s.schedule(self.due),0)
        self.assertEqual(s.deliver(self.due),1)
        self.assertEqual(s.deliver(self.due),0)
        self.assertEqual(len(self.client.get('/v1/notifications',headers=AUTH).json()['items']),1)
    def test_concurrent_scheduler_and_worker(self):
        self.create()
        with ThreadPoolExecutor(max_workers=4) as pool:
            queued = list(pool.map(lambda _:s.schedule(self.due),range(4)))
            sent = list(pool.map(lambda _:s.deliver(self.due),range(4)))
        self.assertEqual(sum(queued),1)
        self.assertEqual(sum(sent),1)
    def test_paid_suppresses_only_this_month(self):
        rid = self.create()['id']
        s.schedule(self.due)
        url = f'/v1/reminders/{rid}/payments/2026-12'
        self.assertEqual(self.client.put(url,headers=AUTH).status_code,200)
        self.assertEqual(self.client.put(url,headers=AUTH).status_code,200)
        self.assertEqual(s.deliver(self.due),0)
        jan = datetime(2027,1,5,3,30,tzinfo=s.UTC)
        self.assertEqual(s.schedule(jan),1)
        self.assertEqual(s.deliver(jan),1)
    def test_paid_before_scheduler(self):
        rid = self.create()['id']
        self.client.put(f'/v1/reminders/{rid}/payments/2026-12',headers=AUTH)
        self.assertEqual(s.schedule(self.due),0)
    def test_update_cancels_pending_and_rejects_stale_version(self):
        rid = self.create()['id']
        s.schedule(self.due)
        h = AUTH | {'If-Match':'1'}
        url = f'/v1/reminders/{rid}'
        r = self.client.put(url,json=BASE | {'title':'New salary'},headers=h)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json()['version'],2)
        self.assertEqual(s.deliver(self.due),0)
        self.assertEqual(self.client.put(url,json=BASE,headers=h).status_code,409)
        self.assertEqual(self.client.delete(url,headers=h).status_code,409)
    def test_delete_cancels_pending(self):
        rid = self.create()['id']
        s.schedule(self.due)
        url = f'/v1/reminders/{rid}'
        self.assertEqual(self.client.delete(url,headers=AUTH | {'If-Match':'1'}).status_code,204)
        self.assertEqual(s.deliver(self.due),0)
        self.assertEqual(self.client.get(url,headers=AUTH).status_code,404)
    def test_retry_then_success(self):
        self.create()
        s.schedule(self.due)
        self.assertEqual(s.deliver(self.due,fail=True),0)
        self.assertEqual(s.deliver(self.due+timedelta(seconds=29)),0)
        self.assertEqual(s.deliver(self.due+timedelta(seconds=30)),1)
    def test_retry_exhaustion_dead_letter(self):
        self.create()
        s.schedule(self.due)
        for offset in range(5):
            s.deliver(self.due+timedelta(hours=offset),fail=True)
        with s.transaction() as db:
            job = db.execute('SELECT * FROM jobs').fetchone()
            self.assertEqual(job['status'],'dead')
            self.assertEqual(job['attempts'],5)
        self.assertEqual(s.deliver(self.due+timedelta(days=1)),0)
    def test_old_reminder_is_skipped(self):
        self.create()
        self.assertEqual(s.schedule(self.due+timedelta(days=2)),0)
        with s.transaction() as db:
            self.assertEqual(db.execute('SELECT period FROM reminders').fetchone()['period'],'2027-01')
    def test_paused_reminder(self):
        self.create(active=False)
        self.assertEqual(s.schedule(self.due),0)
    def test_pagination_and_isolated_inbox(self):
        self.create()
        s.create(s.Reminder(**BASE),'alice','second',self.start)
        page = self.client.get('/v1/reminders?limit=1',headers=AUTH).json()
        self.assertEqual(len(page['items']),1)
        second = self.client.get('/v1/reminders',params={'after':page['next_cursor'],'limit':1},headers=AUTH).json()
        self.assertNotEqual(page['items'][0]['id'],second['items'][0]['id'])
        s.schedule(self.due)
        s.deliver(self.due)
        self.assertEqual(self.client.get('/v1/notifications',headers={'Authorization':'Bearer demo-bob'}).json()['items'],[])

if __name__ == '__main__':
    unittest.main()
