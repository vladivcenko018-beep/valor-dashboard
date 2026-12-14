from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
import sqlite3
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
        last_update TEXT
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS hourly_leads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT,
        date TEXT,
        hour INTEGER,
        count INTEGER,
        UNIQUE(username, date, hour)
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
        c.execute('''INSERT INTO leads (username, approved, total, approved_pct, approved_sum, last_update)
                     VALUES (?, ?, ?, ?, ?, ?)
                     ON CONFLICT(username) DO UPDATE SET
                     approved=excluded.approved,
                     total=excluded.total,
                     approved_pct=excluded.approved_pct,
                     approved_sum=excluded.approved_sum,
                     last_update=excluded.last_update''',
                  (l['username'], l['approved'], l['total'], l['approved_pct'], l['approved_sum'], now))
    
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
    
    c.execute('SELECT username, approved, total, approved_pct, approved_sum FROM leads')
    leads = [{'username': r[0], 'approved': r[1], 'total': r[2], 'approved_pct': r[3], 'approved_sum': r[4]} for r in c.fetchall()]
    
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
