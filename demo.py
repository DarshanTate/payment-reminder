"""Deterministic demonstration with disposable data; sends no real notifications."""
import os
import tempfile
from datetime import datetime, timedelta
from fastapi.testclient import TestClient
import app
import database
os.environ['ALLOW_DEMO_AUTH'] = '1'

with tempfile.TemporaryDirectory() as tmp:
    database.DB = os.path.join(tmp,'demo.db')
    app.init_db()
    start = datetime(2026,12,4,tzinfo=app.UTC)
    due = datetime(2026,12,5,3,30,tzinfo=app.UTC)
    reminder = app.create(app.Reminder(title='Cook salary',category='cook',due_day=5,amount_minor=500000),
                          'alice','demo-create',start)
    print('Created:',reminder)
    print('Due reminders queued:',app.schedule(due))
    print('Duplicate scheduler run:',app.schedule(due))
    print('Simulated failed delivery:',app.deliver(due,fail=True))
    print('Retry after 30 seconds:',app.deliver(due+timedelta(seconds=30)))
    print('Duplicate delivery run:',app.deliver(due+timedelta(seconds=30)))
    with TestClient(app.app) as client:
        print('Alice inbox:',client.get('/v1/notifications',headers={'Authorization':'Bearer demo-alice'}).json())
        print('Bob cannot read Alice reminder:',client.get('/v1/reminders/'+reminder['id'],headers={'Authorization':'Bearer demo-bob'}).status_code)
