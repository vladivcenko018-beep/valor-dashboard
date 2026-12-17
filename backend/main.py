from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
import sqlite3
import json
from datetime import datetime, timedelta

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
        event_id TEXT,
        UNIQUE(username, date, hour)
    )''')
    try:
        c.execute('ALTER TABLE hourly_leads ADD COLUMN event_id TEXT')
    except Exception:
        pass
    c.execute('''CREATE TABLE IF NOT EXISTS hourly_status (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT,
        date TEXT,
        hour INTEGER,
        status TEXT,
        manual INTEGER DEFAULT 0,
        UNIQUE(username, date, hour)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT,
        hour INTEGER,
        username TEXT,
        approved INTEGER,
        cancel_vh INTEGER,
        effective INTEGER,
        created_at TEXT,
        UNIQUE(date, hour, username)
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
    c.execute('''CREATE TABLE IF NOT EXISTS errors (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT,
        message TEXT
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS screenshots (
        date TEXT PRIMARY KEY,
        image_base64 TEXT,
        created_at TEXT
    )''')
    conn.commit()
    conn.close()

init_db()

def work_date_and_hour(now=None):
    if now is None:
        now = datetime.now()
    h = now.hour
    if h < 7:
        return now.strftime("%Y-%m-%d"), 7
    return now.strftime("%Y-%m-%d"), h

@app.get("/")
def root():
    return {"status": "Server is running"}

@app.post("/api/log_error")
async def log_error(request: Request):
    data = await request.json()
    msg = data.get('message', '')
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('INSERT INTO errors (timestamp, message) VALUES (?, ?)',
              (datetime.now().isoformat(), msg))
    conn.commit()
    conn.close()
    return {"status": "ok"}

@app.get("/api/errors")
def get_errors(limit: int = 50):
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('SELECT timestamp, message FROM errors ORDER BY id DESC LIMIT ?', (limit,))
    rows = c.fetchall()
    conn.close()
    return {"errors": [{'timestamp': r[0], 'message': r[1]} for r in rows]}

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
    
    c.execute('SELECT username, approved, total, approved_pct, approved_sum, cancel_vh, last_update FROM leads')
    leads = [{'username': r[0], 'approved': r[1], 'total': r[2], 'approved_pct': r[3],
              'approved_sum': r[4], 'cancel_vh': r[5], 'last_update': r[6]} for r in c.fetchall()]
    
    conn.close()
    return {"statuses": statuses, "leads": leads}

@app.post("/api/snapshot")
async def save_snapshot(request: Request):
    data = await request.json()
    leads = data.get('leads', [])
    date = data.get('date')
    hour = data.get('hour')
    now = datetime.now()
    if not date or hour is None:
        date, hour = work_date_and_hour(now)
    now_iso = now.isoformat()
    
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    
    # Проверяем, есть ли уже ненулевой снимок за этот date/hour
    c.execute('SELECT COUNT(*) FROM snapshots WHERE date = ? AND hour = ? AND effective > 0', (date, hour))
    has_nonzero = c.fetchone()[0] > 0
    
    # Если leads пустой или все 0 — и уже есть ненулевой снимок — не перезаписываем
    if not leads or all((l.get('approved', 0) or 0) + (l.get('cancel_vh', 0) or 0) == 0 for l in leads):
        if has_nonzero and hour != 7:
            conn.close()
            return {"status": "ignored", "date": date, "hour": hour, "reason": "zero_leads_existing_nonzero"}
        # Если hour == 7 и лидов нет — создаём снимок с 0 для всех операторов из statuses
        if hour == 7 and not has_nonzero:
            c.execute('SELECT username FROM statuses')
            users = [r[0] for r in c.fetchall()]
            for u in users:
                c.execute('''INSERT INTO snapshots (date, hour, username, approved, cancel_vh, effective, created_at)
                             VALUES (?, ?, ?, ?, ?, ?, ?)
                             ON CONFLICT(date, hour, username) DO UPDATE SET
                             approved=excluded.approved,
                             cancel_vh=excluded.cancel_vh,
                             effective=excluded.effective,
                             created_at=excluded.created_at''',
                          (date, hour, u, 0, 0, 0, now_iso))
            conn.commit()
            conn.close()
            return {"status": "ok_zero", "date": date, "hour": hour, "count": len(users)}
        conn.close()
        return {"status": "ignored", "date": date, "hour": hour}
    
    for l in leads:
        effective = (l.get('approved', 0) or 0) + (l.get('cancel_vh', 0) or 0)
        c.execute('''INSERT INTO snapshots (date, hour, username, approved, cancel_vh, effective, created_at)
                     VALUES (?, ?, ?, ?, ?, ?, ?)
                     ON CONFLICT(date, hour, username) DO UPDATE SET
                     approved=excluded.approved,
                     cancel_vh=excluded.cancel_vh,
                     effective=excluded.effective,
                     created_at=excluded.created_at''',
                  (date, hour, l['username'], l.get('approved', 0), l.get('cancel_vh', 0), effective, now_iso))
    
    conn.commit()
    conn.close()
    return {"status": "ok", "date": date, "hour": hour, "count": len(leads)}

@app.get("/api/snapshot")
def get_snapshot(date: str = None):
    if not date:
        date, _ = work_date_and_hour()
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('SELECT hour, username, approved, cancel_vh, effective, created_at FROM snapshots WHERE date = ? ORDER BY hour DESC, id DESC', (date,))
    rows = c.fetchall()
    conn.close()
    
    if not rows:
        return {"date": date, "hour": None, "data": {}, "created_at": None}
    
    last_hour = rows[0][0]
    created_at = rows[0][5]
    data = {}
    for r in rows:
        if r[0] == last_hour:
            data[r[1]] = {'approved': r[2], 'cancel_vh': r[3], 'effective': r[4]}
    return {"date": date, "hour": last_hour, "data": data, "created_at": created_at}

@app.get("/api/snapshots")
def get_snapshots(date: str = None):
    if not date:
        date, _ = work_date_and_hour()
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('SELECT id, hour, username, approved, cancel_vh, effective, created_at FROM snapshots WHERE date = ? ORDER BY hour, id', (date,))
    rows = c.fetchall()
    conn.close()
    
    result = []
    for r in rows:
        result.append({
            'id': r[0], 'hour': r[1], 'username': r[2], 'approved': r[3],
            'cancel_vh': r[4], 'effective': r[5], 'created_at': r[6]
        })
    return {"date": date, "snapshots": result}

@app.post("/api/add_hourly")
async def add_hourly(request: Request):
    data = await request.json()
    username = data.get('username')
    date = data.get('date')
    hour = data.get('hour')
    count = data.get('count', 0)
    event_id = data.get('event_id')
    
    if not username or not date or hour is None:
        return {"status": "error", "message": "missing fields"}
    
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    
    if event_id:
        c.execute('SELECT id FROM hourly_leads WHERE event_id = ?', (event_id,))
        if c.fetchone():
            conn.close()
            return {"status": "duplicate", "event_id": event_id}
    
    c.execute('''INSERT INTO hourly_leads (username, date, hour, count, event_id)
                 VALUES (?, ?, ?, ?, ?)
                 ON CONFLICT(username, date, hour) DO UPDATE SET
                 count = count + excluded.count''',
              (username, date, hour, count, event_id))
    conn.commit()
    conn.close()
    return {"status": "ok"}

@app.post("/api/add_hourly_batch")
async def add_hourly_batch(request: Request):
    data = await request.json()
    items = data.get('items', [])
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    added = 0
    dup = 0
    for item in items:
        username = item.get('username')
        date = item.get('date')
        hour = item.get('hour')
        count = item.get('count', 0)
        event_id = item.get('event_id')
        if not username or not date or hour is None:
            continue
        if event_id:
            c.execute('SELECT id FROM hourly_leads WHERE event_id = ?', (event_id,))
            if c.fetchone():
                dup += 1
                continue
        c.execute('''INSERT INTO hourly_leads (username, date, hour, count, event_id)
                     VALUES (?, ?, ?, ?, ?)
                     ON CONFLICT(username, date, hour) DO UPDATE SET
                     count = count + excluded.count''',
                  (username, date, hour, count, event_id))
        added += 1
    conn.commit()
    conn.close()
    return {"status": "ok", "added": added, "duplicates": dup}

@app.get("/api/hourly")
def get_hourly(date: str = None):
    if not date:
        date, _ = work_date_and_hour()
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

@app.get("/api/hourly_recalc")
def hourly_recalc(date: str = None):
    """Пересчёт hourly_leads по всем снимкам хронологически (перезапись)."""
    if not date:
        date, _ = work_date_and_hour()
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    
    c.execute('SELECT id, hour, username, effective FROM snapshots WHERE date = ? ORDER BY hour, id', (date,))
    rows = c.fetchall()
    
    # Группируем по hour: для каждого hour — dict username->effective (берём последний id в этом hour)
    by_hour = {}
    for sid, hour, username, effective in rows:
        if hour not in by_hour:
            by_hour[hour] = {}
        by_hour[hour][username] = {'effective': effective, 'id': sid}
    
    hours_sorted = sorted(by_hour.keys())
    
    # Удаляем старые hourly_leads за дату
    c.execute('DELETE FROM hourly_leads WHERE date = ?', (date,))
    
    # Для каждой пары (A -> B) считаем дельту и пишем в hour B
    for i in range(1, len(hours_sorted)):
        hA = hours_sorted[i-1]
        hB = hours_sorted[i]
        usersA = by_hour[hA]
        usersB = by_hour[hB]
        all_users = set(usersA.keys()) | set(usersB.keys())
        for u in all_users:
            effA = usersA.get(u, {}).get('effective', 0)
            effB = usersB.get(u, {}).get('effective', 0)
            delta = effB - effA
            if delta > 0:
                idA = usersA.get(u, {}).get('id', 0)
                idB = usersB.get(u, {}).get('id', 0)
                event_id = f"{idA}_{idB}"
                c.execute('''INSERT INTO hourly_leads (username, date, hour, count, event_id)
                             VALUES (?, ?, ?, ?, ?)
                             ON CONFLICT(username, date, hour) DO UPDATE SET
                             count = count + excluded.count''',
                          (u, date, hB, delta, event_id))
    
    conn.commit()
    conn.close()
    return {"status": "ok", "date": date, "hours": hours_sorted}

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

@app.post("/api/set_hourly_status_batch")
async def set_hourly_status_batch(request: Request):
    data = await request.json()
    items = data.get('items', [])
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    added = 0
    for item in items:
        username = item.get('username')
        date = item.get('date')
        hour = item.get('hour')
        status = item.get('status')
        manual = item.get('manual', 0)
        if not username or not date or hour is None or not status:
            continue
        c.execute('SELECT status, manual FROM hourly_status WHERE username=? AND date=? AND hour=?',
                  (username, date, hour))
        row = c.fetchone()
        if row and row[0] == 'green' and row[1] == 0 and status != 'green':
            continue
        c.execute('''INSERT INTO hourly_status (username, date, hour, status, manual)
                     VALUES (?, ?, ?, ?, ?)
                     ON CONFLICT(username, date, hour) DO UPDATE SET
                     status=excluded.status,
                     manual=excluded.manual''',
                  (username, date, hour, status, manual))
        added += 1
    conn.commit()
    conn.close()
    return {"status": "ok", "added": added}

@app.get("/api/hourly_status")
def get_hourly_status(date: str = None):
    if not date:
        date, _ = work_date_and_hour()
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

@app.get("/api/logs")
def get_logs(limit: int = 20):
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('SELECT timestamp, statuses_count, leads_count FROM sync_log ORDER BY id DESC LIMIT ?', (limit,))
    rows = c.fetchall()
    conn.close()
    return {"logs": [{'timestamp': r[0], 'statuses_count': r[1], 'leads_count': r[2]} for r in rows]}

@app.get("/api/export_csv")
def export_csv(date: str = None):
    if not date:
        date, _ = work_date_and_hour()
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('SELECT username, hour, count FROM hourly_leads WHERE date = ?', (date,))
    rows = c.fetchall()
    conn.close()
    
    lines = ["username,hour,count"]
    for r in rows:
        lines.append(f"{r[0]},{r[1]},{r[2]}")
    return {"date": date, "csv": "\n".join(lines)}

@app.get("/api/export_full_log")
def export_full_log(date: str = None):
    """Полный лог за день для анализа (JSON)."""
    if not date:
        date, _ = work_date_and_hour()
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    
    c.execute('SELECT id, hour, username, approved, cancel_vh, effective, created_at FROM snapshots WHERE date = ? ORDER BY hour, id', (date,))
    snapshots = [{'id': r[0], 'hour': r[1], 'username': r[2], 'approved': r[3], 'cancel_vh': r[4], 'effective': r[5], 'created_at': r[6]} for r in c.fetchall()]
    
    c.execute('SELECT username, hour, count, event_id FROM hourly_leads WHERE date = ? ORDER BY hour', (date,))
    hourly = [{'username': r[0], 'hour': r[1], 'count': r[2], 'event_id': r[3]} for r in c.fetchall()]
    
    c.execute('SELECT username, hour, status, manual FROM hourly_status WHERE date = ? ORDER BY hour', (date,))
    hourly_status = [{'username': r[0], 'hour': r[1], 'status': r[2], 'manual': r[3]} for r in c.fetchall()]
    
    c.execute('SELECT timestamp, statuses_count, leads_count FROM sync_log ORDER BY id DESC LIMIT 100')
    logs = [{'timestamp': r[0], 'statuses_count': r[1], 'leads_count': r[2]} for r in c.fetchall()]
    
    c.execute('SELECT timestamp, message FROM errors ORDER BY id DESC LIMIT 50')
    errors = [{'timestamp': r[0], 'message': r[1]} for r in c.fetchall()]
    
    c.execute('SELECT username, is_online, shift_time, last_update FROM statuses')
    statuses = [{'username': r[0], 'is_online': bool(r[1]), 'shift_time': r[2], 'last_update': r[3]} for r in c.fetchall()]
    
    c.execute('SELECT username, approved, total, approved_pct, approved_sum, cancel_vh, last_update FROM leads')
    leads = [{'username': r[0], 'approved': r[1], 'total': r[2], 'approved_pct': r[3], 'approved_sum': r[4], 'cancel_vh': r[5], 'last_update': r[6]} for r in c.fetchall()]
    
    conn.close()
    return {
        'date': date,
        'snapshots': snapshots,
        'hourly': hourly,
        'hourly_status': hourly_status,
        'logs': logs,
        'errors': errors,
        'statuses': statuses,
        'leads': leads
    }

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

@app.post("/api/save_screenshot")
async def save_screenshot(request: Request):
    data = await request.json()
    date = data.get('date')
    image_base64 = data.get('image_base64')
    if not date or not image_base64:
        return {"status": "error", "message": "missing fields"}
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    now = datetime.now().isoformat()
    c.execute('INSERT OR REPLACE INTO screenshots (date, image_base64, created_at) VALUES (?, ?, ?)',
              (date, image_base64, now))
    conn.commit()
    conn.close()
    return {"status": "ok", "date": date}

@app.get("/api/get_screenshot")
def get_screenshot(date: str):
    if not date:
        return {"status": "error", "message": "missing date"}
    conn = sqlite3.connect('valor.db')
    c = conn.cursor()
    c.execute('SELECT image_base64, created_at FROM screenshots WHERE date = ?', (date,))
    row = c.fetchone()
    conn.close()
    if row:
        return {"date": date, "image_base64": row[0], "created_at": row[1]}
    return {"date": date, "image_base64": None}
