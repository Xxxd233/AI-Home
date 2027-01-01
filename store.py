import dreams
import contact
import life
import promises
import relationship
"""Single owner, separate resident histories. SQL shared by Postgres and SQLite."""
from retrieval import SCHEMA as LABEL_SCHEMA
from home_memory import SCHEMA
from formation import SCHEMA as FORMATION_SCHEMA
import contextlib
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
CREATE TABLE IF NOT EXISTS boundary(
 resident TEXT PRIMARY KEY REFERENCES resident(id), paused INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS chat_options(
 resident TEXT, request_id TEXT, options TEXT NOT NULL,
 PRIMARY KEY(resident,request_id),
 FOREIGN KEY(resident,request_id) REFERENCES turn(resident,request_id));
CREATE TABLE IF NOT EXISTS room_request(
 initiator TEXT, request_id TEXT, payload TEXT NOT NULL, result TEXT,
 PRIMARY KEY(initiator,request_id));
CREATE TABLE IF NOT EXISTS attempt(
 resident TEXT REFERENCES resident(id), request_id TEXT, provider TEXT, model TEXT,
 status TEXT, ms INTEGER, input_tokens INTEGER, output_tokens INTEGER,
 estimated_usd DOUBLE PRECISION, created BIGINT);
"""

def now():
    return time.time_ns() // 1000000

@contextmanager
def db(*, sqlite_path=None):
    url = os.getenv("DATABASE_URL") if sqlite_path is None else None
    if url:
        import psycopg
        from psycopg.rows import dict_row
        conn = psycopg.connect(url, row_factory=dict_row)
    else:
        conn = sqlite3.connect(sqlite_path or os.getenv("HOME_DB","home.sqlite"), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            def query(sql,*args):
                cur = conn.execute(sql.replace("?", "%s") if url else sql, args)
                return [dict(row) for row in cur.fetchall()] if cur.description else []
            def stream(sql,*args):
                # PostgreSQL needs a named cursor to avoid buffering the full result.
                with contextlib.closing(conn.cursor(name="home_export") if url else conn.cursor()) as cur:
                    cur.execute(sql.replace("?", "%s") if url else sql,args)
                    while rows:=cur.fetchmany(128):
                        for row in rows:
                            yield dict(row)
            query.stream=stream
            yield query
    finally:
        conn.close()

def init(*, sqlite_path=None):
    import rooms
    import peer_memory
    import reflection
    import spending
    with db(sqlite_path=sqlite_path) as q:
        for sql in (DDL + spending.SCHEMA).split(";"):
            if sql.strip():
                q(sql)
        q(SCHEMA)
        q(LABEL_SCHEMA)
        q(FORMATION_SCHEMA)
        q(relationship.SCHEMA)
        q(promises.SCHEMA)
        q(life.SCHEMA)
        q(contact.SCHEMA)
        q(dreams.SCHEMA)
        q(reflection.SCHEMA)
        q(rooms.SCHEMA)
        q(peer_memory.SCHEMA)
        q("CREATE INDEX IF NOT EXISTS peer_repeats ON peer_log(resident,peer,fingerprint,created)")
        q("CREATE INDEX IF NOT EXISTS memory_retirements ON memory(resident,topic,revision) WHERE fact=''")
        q("CREATE INDEX IF NOT EXISTS memory_sources ON memory(resident,topic,source,revision)")
        q("CREATE INDEX IF NOT EXISTS due_tasks ON promise(state,planned)")
        q("CREATE INDEX IF NOT EXISTS rel_day ON relationship_log(resident,day_key,fingerprint)")
        # Additive upgrade from 0.1. Keep prior usage records as legacy rows.
        if sqlite_path is None and os.getenv("DATABASE_URL"):
            columns={x["column_name"] for x in q(
                "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='attempt'")}
        else:
            columns={x["name"] for x in q("PRAGMA table_info(attempt)")}
        for k,t in (("run_id","TEXT"),("stage","TEXT"),("seq","INTEGER"),
                    ("reserved_microusd","BIGINT"),("charge_microusd","BIGINT")):
            if k not in columns:
                q(f"ALTER TABLE attempt ADD COLUMN {k} {t}")
        q("CREATE INDEX IF NOT EXISTS attempt_history ON attempt(resident,request_id,created)")
        q("CREATE INDEX IF NOT EXISTS house_day ON attempt(created)")
        q("CREATE INDEX IF NOT EXISTS attempt_day ON attempt(resident,created)")
        q("CREATE INDEX IF NOT EXISTS recent_turns ON turn(resident,created)")
