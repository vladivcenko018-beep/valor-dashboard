from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
import sqlite3
import json
from datetime import datetime

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

def init_db():
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS statuses (
        username TEXT PRIMARY KEY,
        is_online INTEGER,
        shift_time TEXT,
        last_update TEXT
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS leads (
        username TEXT PRIMARY KEY,
        approved INTEGER,
        total INTEGER,
        approved_pct REAL,
        approved_sum REAL,
        cancel_vh INTEGER DEFAULT 0,
        last_update TEXT
    )''')
    # миграция: если cancel_vh ещё нет
    try:
        c.execute('ALTER TABLE leads ADD COLUMN cancel_vh INTEGER DEFAULT 0')
    except Exception:
        pass
    c.execute('''CREATE TABLE IF NOT EXISTS hourly_leads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT,
        date TEXT,
        hour INTEGER,
        count INTEGER,
        UNIQUE(username, date, hour)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS hourly_status (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT,
        date TEXT,
        hour INTEGER,
        status TEXT,
        manual INTEGER DEFAULT 0,
        UNIQUE(username, date, hour)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS schedule (
        id INTEGER PRIMARY KEY,
        data TEXT,
        updated_at TEXT
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS sync_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT,
        statuses_count INTEGER,
        leads_count INTEGER
    )''')
    conn.commit()
    conn.close()

init_db()

@app.get("/")
def root():
    return {"status": "Server is running"}

@app.post("/api/sync")
async def sync(request: Request):
    data = await request.json()
    statuses = data.get('statuses', [])
    leads = data.get('leads', [])
    now = datetime.now().isoformat()
    
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    
    for s in statuses:
        c.execute('''INSERT INTO statuses (username, is_online, shift_time, last_update)
                     VALUES (?, ?, ?, ?)
                     ON CONFLICT(username) DO UPDATE SET
                     is_online=excluded.is_online,
                     shift_time=excluded.shift_time,
                     last_update=excluded.last_update''',
                  (s['name'], 1 if s['isOnline'] else 0, s['shiftTime'], now))
    
    for l in leads:
        c.execute('''INSERT INTO leads (username, approved, total, approved_pct, approved_sum, cancel_vh, last_update)
                     VALUES (?, ?, ?, ?, ?, ?, ?)
                     ON CONFLICT(username) DO UPDATE SET
                     approved=excluded.approved,
                     total=excluded.total,
                     approved_pct=excluded.approved_pct,
                     approved_sum=excluded.approved_sum,
                     cancel_vh=excluded.cancel_vh,
                     last_update=excluded.last_update''',
                  (l['username'], l['approved'], l['total'], l['approved_pct'],
                   l['approved_sum'], l.get('cancel_vh', 0), now))
    
    c.execute('INSERT INTO sync_log (timestamp, statuses_count, leads_count) VALUES (?, ?, ?)',
              (now, len(statuses), len(leads)))
    
    conn.commit()
    conn.close()
    return {"status": "ok", "statuses": len(statuses), "leads": len(leads)}

@app.get("/api/stats")
def get_stats():
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    
    c.execute('SELECT username, is_online, shift_time FROM statuses')
    statuses = [{'name': r[0], 'isOnline': bool(r[1]), 'shiftTime': r[2]} for r in c.fetchall()]
    
    c.execute('SELECT username, approved, total, approved_pct, approved_sum, cancel_vh FROM leads')
    leads = [{'username': r[0], 'approved': r[1], 'total': r[2], 'approved_pct': r[3],
              'approved_sum': r[4], 'cancel_vh': r[5]} for r in c.fetchall()]
    
    conn.close()
    return {"statuses": statuses, "leads": leads}

@app.post("/api/add_hourly")
async def add_hourly(request: Request):
    data = await request.json()
    username = data.get('username')
    date = data.get('date')
    hour = data.get('hour')
    count = data.get('count', 0)
    
    if not username or not date or hour is None:
        return {"status": "error", "message": "missing fields"}
    
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('''INSERT INTO hourly_leads (username, date, hour, count)
                 VALUES (?, ?, ?, ?)
                 ON CONFLICT(username, date, hour) DO UPDATE SET
                 count = count + excluded.count''',
              (username, date, hour, count))
    conn.commit()
    conn.close()
    return {"status": "ok"}

@app.get("/api/hourly")
def get_hourly(date: str = None):
    if not date:
        date = datetime.now().strftime("%Y-%m-%d")
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('SELECT username, hour, count FROM hourly_leads WHERE date = ?', (date,))
    rows = c.fetchall()
    conn.close()
    
    result = {}
    for username, hour, count in rows:
        if username not in result:
            result[username] = {}
        result[username][hour] = count
    return {"date": date, "data": result}

@app.post("/api/set_hourly_status")
async def set_hourly_status(request: Request):
    data = await request.json()
    username = data.get('username')
    date = data.get('date')
    hour = data.get('hour')
    status = data.get('status')
    manual = data.get('manual', 0)
    
    if not username or not date or hour is None or not status:
        return {"status": "error", "message": "missing fields"}
    
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    
    c.execute('SELECT status, manual FROM hourly_status WHERE username=? AND date=? AND hour=?',
              (username, date, hour))
    row = c.fetchone()
    
    if row and row[0] == 'green' and row[1] == 0 and status != 'green':
        pass
    else:
        c.execute('''INSERT INTO hourly_status (username, date, hour, status, manual)
                     VALUES (?, ?, ?, ?, ?)
                     ON CONFLICT(username, date, hour) DO UPDATE SET
                     status=excluded.status,
                     manual=excluded.manual''',
                  (username, date, hour, status, manual))
    
    conn.commit()
    conn.close()
    return {"status": "ok"}

@app.get("/api/hourly_status")
def get_hourly_status(date: str = None):
    if not date:
        date = datetime.now().strftime("%Y-%m-%d")
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('SELECT username, hour, status, manual FROM hourly_status WHERE date = ?', (date,))
    rows = c.fetchall()
    conn.close()
    
    result = {}
    for username, hour, status, manual in rows:
        if username not in result:
            result[username] = {}
        result[username][hour] = {'status': status, 'manual': manual}
    return {"date": date, "data": result}

@app.post("/api/set_lead")
async def set_lead(request: Request):
    data = await request.json()
    username = data.get('username')
    date = data.get('date')
    hour = data.get('hour')
    count = data.get('count', 0)
    
    if not username or not date or hour is None:
        return {"status": "error", "message": "missing fields"}
    
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('''INSERT INTO hourly_leads (username, date, hour, count)
                 VALUES (?, ?, ?, ?)
                 ON CONFLICT(username, date, hour) DO UPDATE SET
                 count = excluded.count''',
              (username, date, hour, count))
    conn.commit()
    conn.close()
    return {"status": "ok"}

@app.post("/api/schedule")
async def save_schedule(request: Request):
    data = await request.json()
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    now = datetime.now().isoformat()
    c.execute('INSERT OR REPLACE INTO schedule (id, data, updated_at) VALUES (1, ?, ?)',
              (json.dumps(data, ensure_ascii=False), now))
    conn.commit()
    conn.close()
    return {"status": "ok"}

@app.get("/api/schedule")
def get_schedule():
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('SELECT data, updated_at FROM schedule WHERE id = 1')
    row = c.fetchone()
    conn.close()
    if row:
        return {"data": json.loads(row[0]), "updated_at": row[1]}
    return {"data": None}
