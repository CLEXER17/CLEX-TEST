"""SQLite storage. Lives on the Railway volume, so redeploys keep everything."""
import json
import os
import sqlite3
import time
from contextlib import contextmanager

DATA_DIR = os.getenv("DATA_DIR") or os.getenv("RAILWAY_VOLUME_MOUNT_PATH") or "./data"
PATH = os.path.join(DATA_DIR, "clexer_s12.db")    # first name of the file, kept so existing data is found

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT, status TEXT DEFAULT 'ok', blocked INTEGER DEFAULT 0,
  start_balance REAL DEFAULT 1000, balance REAL DEFAULT 1000, leverage INTEGER DEFAULT 10,
  mult REAL DEFAULT 1, run INTEGER DEFAULT 1, trading INTEGER DEFAULT 1, alerts INTEGER DEFAULT 1,
  images INTEGER DEFAULT 1, anim INTEGER DEFAULT 1, pin INTEGER DEFAULT 0,
  state TEXT DEFAULT '', skipped INTEGER DEFAULT 0, created INTEGER);
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY AUTOINCREMENT, prio INTEGER DEFAULT 0, body TEXT, tries INTEGER DEFAULT 0,
  due INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS zc_coins(symbol TEXT PRIMARY KEY, status TEXT DEFAULT 'on', pos INTEGER);
CREATE TABLE IF NOT EXISTS zc_state(symbol TEXT, tf TEXT, body TEXT, PRIMARY KEY(symbol, tf));
CREATE TABLE IF NOT EXISTS zc_trades(
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, tf TEXT, side TEXT, status TEXT, entry REAL, sl REAL, tp REAL,
  rr REAL, strength INTEGER, placed INTEGER, opened INTEGER, closed INTEGER, exit REAL, reason TEXT, net REAL,
  fees REAL, r REAL, margin REAL, lev REAL, msg INTEGER, chan_msg INTEGER);
CREATE INDEX IF NOT EXISTS zc_open ON zc_trades(status);
CREATE TABLE IF NOT EXISTS zc_demo(
  id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER, symbol TEXT, tf TEXT, side TEXT, status TEXT, coid TEXT,
  order_id TEXT, entry REAL, sl REAL, tp REAL, qty REAL, lev REAL, margin REAL, stage INTEGER DEFAULT 0,
  position_id TEXT, hedge INTEGER, sent INTEGER, opened INTEGER, closed INTEGER, exit REAL, reason TEXT, net REAL,
  final INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS zc_demo_open ON zc_demo(status);
"""

con = None


def connect():
    global con
    os.makedirs(DATA_DIR, exist_ok=True)
    con = sqlite3.connect(PATH, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=FULL")
    con.executescript(SCHEMA)
    if "acct" not in {r[1] for r in con.execute("PRAGMA table_info(zc_demo)")}:
        con.execute("ALTER TABLE zc_demo ADD COLUMN acct TEXT DEFAULT 'demo'")     # demo or real
    have = {r[1] for r in con.execute("PRAGMA table_info(zc_trades)")}
    for col, kind in (("stage", "INTEGER DEFAULT 0"), ("cur_sl", "REAL")):    # databases made by the first version
        if col not in have:
            con.execute(f"ALTER TABLE zc_trades ADD COLUMN {col} {kind}")


@contextmanager
def tx():
    """All writes inside are saved together or not at all."""
    con.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        con.execute("ROLLBACK")
        raise
    con.execute("COMMIT")


def run(sql, *a):
    return con.execute(sql, a)


def rows(sql, *a):
    return [dict(r) for r in con.execute(sql, a)]


def one(sql, *a):
    r = con.execute(sql, a).fetchone()
    return dict(r) if r else None


def get(k, default=None):
    r = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(r[0]) if r else default


def put(k, v):
    con.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))


def user(uid):
    return one("SELECT * FROM users WHERE id=?", uid)


def set_user(uid, **kw):
    con.execute(f"UPDATE users SET {','.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), uid))


def queue(body, prio=0):
    con.execute("INSERT INTO outbox(prio,body) VALUES(?,?)", (prio, json.dumps(body)))


def insert(table, **kw):
    return con.execute(f"INSERT INTO {table}({','.join(kw)}) VALUES({','.join('?' * len(kw))})",
                       tuple(kw.values())).lastrowid


def backup():
    """Consistent copy of the live database, returned as bytes."""
    p = PATH + ".backup"
    dst = sqlite3.connect(p)
    with dst:
        con.backup(dst)
        dst.execute("DELETE FROM kv WHERE k='api'")    # BingX keys never leave the server
    dst.execute("VACUUM")
    dst.close()
    with open(p, "rb") as f:
        data = f.read()
    os.remove(p)
    return data


def restore(data):
    """Validate an uploaded backup, keep the current file as .before_restore, then swap."""
    p = PATH + ".upload"
    with open(p, "wb") as f:
        f.write(data)
    try:
        test = sqlite3.connect(p)
        ok = test.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        names = {r[0] for r in test.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("kv", "users", "outbox"):
            have = {r[1] for r in test.execute(f"PRAGMA table_info({table})")}
            want = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            ok = ok and table in names and want <= have
        test.close()
        if not ok:
            raise ValueError
    except (sqlite3.DatabaseError, ValueError):
        os.remove(p)
        raise ValueError("That file is not a valid CLEXER backup.")
    with open(PATH + ".before_restore", "wb") as f:
        f.write(backup())
    con.close()
    for ext in ("-wal", "-shm"):
        if os.path.exists(PATH + ext):
            os.remove(PATH + ext)
    os.replace(p, PATH)
    connect()


now_ms = lambda: int(time.time() * 1000)
