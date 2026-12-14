"""Single owner, separate resident histories. SQL shared by Postgres and SQLite."""
import os, sqlite3, time
from contextlib import contextmanager

DDL = """
CREATE TABLE IF NOT EXISTS resident(id TEXT PRIMARY KEY, persona TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS turn(
 resident TEXT REFERENCES resident(id), request_id TEXT, ordinal INTEGER NOT NULL,
 question TEXT NOT NULL, answer TEXT NOT NULL, model TEXT NOT NULL, recalled TEXT NOT NULL,
 created BIGINT NOT NULL, PRIMARY KEY(resident,request_id), UNIQUE(resident,ordinal));
CREATE TABLE IF NOT EXISTS memory(
 resident TEXT, topic TEXT, revision INTEGER, fact TEXT NOT NULL, source TEXT NOT NULL,
 created BIGINT NOT NULL, PRIMARY KEY(resident,topic,revision),
 FOREIGN KEY(resident,source) REFERENCES turn(resident,request_id));
CREATE TABLE IF NOT EXISTS attempt(
 resident TEXT REFERENCES resident(id), request_id TEXT, provider TEXT, model TEXT,
 status TEXT, ms INTEGER, input_tokens INTEGER, output_tokens INTEGER,
 estimated_usd DOUBLE PRECISION, created BIGINT);
"""

def now():
    return time.time_ns() // 1000000

@contextmanager
def db():
    url = os.getenv("DATABASE_URL")
    if url:
        import psycopg
        from psycopg.rows import dict_row
        conn = psycopg.connect(url, row_factory=dict_row)
    else:
        conn = sqlite3.connect(os.getenv("HOME_DB","home.sqlite"), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            def query(sql,*args):
                cur = conn.execute(sql.replace("?", "%s") if url else sql, args)
                return [dict(row) for row in cur.fetchall()] if cur.description else []
            yield query
    finally:
        conn.close()

def init():
    with db() as q:
        for sql in DDL.split(";"):
            if sql.strip():
                q(sql)
        # Additive upgrade from 0.1. Keep prior usage records as legacy rows.
        if os.getenv("DATABASE_URL"):
            columns={x["column_name"] for x in q(
                "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='attempt'")}
        else:
            columns={x["name"] for x in q("PRAGMA table_info(attempt)")}
        for k,t in (("run_id","TEXT"),("stage","TEXT"),("seq","INTEGER")):
            if k not in columns:
                q(f"ALTER TABLE attempt ADD COLUMN {k} {t}")
        q("CREATE INDEX IF NOT EXISTS attempt_history ON attempt(resident,request_id,created)")

def recall(q,r,text):
    rows = q("""SELECT m.topic,m.fact,m.source,m.revision FROM memory m JOIN
      (SELECT topic,MAX(revision) rev FROM memory WHERE resident=? GROUP BY topic) x
      ON m.topic=x.topic AND m.revision=x.rev WHERE m.resident=? ORDER BY created DESC, m.topic""",r,r)
    return [m for m in rows if m["fact"] and m["topic"].casefold() in text.casefold()][:6]
