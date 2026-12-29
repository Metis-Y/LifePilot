"""A small transactional store shared by the web app and the MCP server."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from uuid import uuid4

from redis.exceptions import RedisError

from .config import REDIS_PREFIX, connect_pg
from .seed import fixtures


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def uid():
    return uuid4().hex


class Store:
    def __init__(self, path="runtime/pilot.sqlite", dsn="", first=None, cache=None):
        self.path, self.dsn = path, dsn
        self.cache = cache
        if not dsn:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        serial = "BIGSERIAL PRIMARY KEY" if dsn else "INTEGER PRIMARY KEY AUTOINCREMENT"
        with self.tx() as q:
            if dsn:
                q("CREATE SCHEMA IF NOT EXISTS lifepilot")
                if q("SELECT current_schema() AS name").fetchone()["name"] != "lifepilot":
                    raise PermissionError("当前账号无法使用 lifepilot schema")
            for statement in [
                "CREATE TABLE IF NOT EXISTS instance(name TEXT PRIMARY KEY, value TEXT NOT NULL)",
                """CREATE TABLE IF NOT EXISTS events(
                    id TEXT PRIMARY KEY, day TEXT, domain TEXT, title TEXT,
                    start_at TEXT, end_at TEXT, place TEXT, editable INTEGER, version INTEGER DEFAULT 0)""",
                "CREATE INDEX IF NOT EXISTS events_day ON events(day,domain)",
                "CREATE TABLE IF NOT EXISTS notices(id INTEGER PRIMARY KEY,day TEXT,body TEXT)",
                "CREATE TABLE IF NOT EXISTS memories(id TEXT PRIMARY KEY,kind TEXT,body TEXT,embedding TEXT)",
                "CREATE TABLE IF NOT EXISTS threads(id TEXT PRIMARY KEY,title TEXT,summary TEXT DEFAULT '',cursor INTEGER DEFAULT 0)",
                f"""CREATE TABLE IF NOT EXISTS messages(id {serial},thread_id TEXT REFERENCES threads(id),
                    role TEXT,body TEXT,meta TEXT)""",
                """CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY,thread_id TEXT REFERENCES threads(id),
                    payload TEXT,status TEXT)""",
                "CREATE UNIQUE INDEX IF NOT EXISTS one_pending ON proposals(thread_id) WHERE status='pending'",
            ]:
                q(statement)
            q("INSERT INTO instance VALUES ('cache_id',?) ON CONFLICT(name) DO NOTHING", (uid(),))
            self.cache_id = q("SELECT value FROM instance WHERE name='cache_id'").fetchone()["value"]
            if not q("SELECT 1 FROM events LIMIT 1").fetchone():
                events, notes, memories = fixtures(first or date.today())
                q("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,0)", events, many=True)
                q("INSERT INTO notices VALUES (?,?,?)", notes, many=True)
                q("INSERT INTO memories VALUES (?,?,?,NULL)", memories, many=True)

    @contextmanager
    def tx(self, write=True):
        if self.dsn:
            from psycopg.rows import dict_row
            db = connect_pg(self.dsn, row_factory=dict_row)
            db.execute("SET search_path TO lifepilot, public")
        else:
            db = sqlite3.connect(self.path, timeout=10)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")

        def query(sql, args=(), many=False):
            if self.dsn:
                sql = sql.replace("?", "%s")
            if many:
                return db.cursor().executemany(sql, args)
            return db.execute(sql, args)

        try:
            yield query
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def rows(self, sql, args=()):
        with self.tx(write=False) as q:
            return [dict(row) for row in q(sql, args).fetchall()]

    def events(self, day, domain=None):
        # Cache only immutable fixture data. Work and all-domain reads must reflect approvals immediately.
        cached = self.cache is not None and domain in ("study", "life")
        if cached:
            key = f"{REDIS_PREFIX}{self.cache_id}:v1:{domain}:{day}"
            try:
                raw = self.cache.get(key)
                if raw:
                    data = json.loads(raw)
                    if isinstance(data, list) and all(isinstance(r, dict) and r.get("domain") == domain
                                                     and r.get("day") == day and r.get("editable") == 0 for r in data):
                        return data
            except (RedisError, ValueError):
                cached = False
        where, args = (" AND domain=?", (day, domain)) if domain else ("", (day,))
        rows = self.rows("SELECT * FROM events WHERE day=?" + where + " ORDER BY start_at", args)
        if cached:
            try:
                self.cache.set(key, dump(rows), ex=300)
            except RedisError:
                pass
        return rows

    def threads(self):
        return self.rows("""SELECT t.id,t.title,MAX(m.id) AS last_id FROM threads t
                          JOIN messages m ON m.thread_id=t.id GROUP BY t.id,t.title ORDER BY last_id DESC""")

    def history(self, thread):
        rows = self.rows("SELECT * FROM messages WHERE thread_id=? ORDER BY id", (thread,))
        proposals = {p["id"]: p["status"] for p in self.rows(
            "SELECT id,status FROM proposals WHERE thread_id=?", (thread,))}
        for row in rows:
            meta = row["meta"] = json.loads(row["meta"])
            if meta.get("proposal"):
                meta["proposal"]["status"] = proposals[meta["proposal"]["id"]]
        return rows

    def context(self, thread):
        info = self.rows("SELECT * FROM threads WHERE id=?", (thread,))
        if not info:
            return "", [], None
        rows = self.rows("SELECT id,role,body FROM messages WHERE thread_id=? AND id>? ORDER BY id",
                         (thread, info[0]["cursor"]))
        pending = self.rows("SELECT payload FROM proposals WHERE thread_id=? AND status='pending'", (thread,))
        return info[0]["summary"], rows, json.loads(pending[0]["payload"]) if pending else None

    def save_turn(self, thread, question, reply, meta, change, summary, cursor):
        with self.tx() as q:
            q("INSERT INTO threads(id,title) VALUES(?,?) ON CONFLICT(id) DO NOTHING", (thread, question[:28]))
            if cursor:
                q("UPDATE threads SET summary=?,cursor=? WHERE id=?", (summary, cursor, thread))
            if change or meta.get("route", {}).get("intent") == "plan":
                q("UPDATE proposals SET status='stale' WHERE thread_id=? AND status='pending'", (thread,))
            if change:
                pid = uid()
                q("INSERT INTO proposals VALUES(?,?,?,'pending')", (pid, thread, dump(change)))
                meta["proposal"] = dict(change, id=pid, status="pending")
            q("INSERT INTO messages(thread_id,role,body,meta) VALUES(?,?,?,?)",
              [(thread, "user", question, "{}"), (thread, "assistant", reply, dump(meta))], many=True)

    def decide(self, pid, accept):
        with self.tx() as q:
            status = "accepted" if accept else "cancelled"
            row = q("""UPDATE proposals SET status=? WHERE id=? AND status='pending'
                       RETURNING thread_id,payload""", (status, pid)).fetchone()
            if not row:
                return {"status": "expired", "message": "方案已处理或被替换，请刷新会话。"}
            p = json.loads(row["payload"])
            message = "已取消，原日程保持不变。"
            if accept:
                updated = q("""UPDATE events SET start_at=?, end_at=?, version=version+1
                             WHERE id=? AND day=? AND version=? AND editable=1""",
                            (p["start"], p["end"], p["event_id"], p["day"], p["version"]))
                if updated.rowcount != 1:
                    q("UPDATE proposals SET status='stale' WHERE id=?", (pid,))
                    status, message = "stale", "日程已变化，请重新规划。"
                else:
                    event = q("SELECT * FROM events WHERE id=?", (p["event_id"],)).fetchone()
                    if (event["start_at"], event["end_at"]) != (p["start"], p["end"]):
                        raise RuntimeError("回读失败")
                    message = f"已将 {p['day']} 的{p['title']}调整到 {p['start']}–{p['end']}。"
                    q("INSERT INTO memories VALUES(?,'episodic',?,NULL)", (uid(), message))
            q("INSERT INTO messages(thread_id,role,body,meta) VALUES(?,'assistant',?,'{}')",
              (row["thread_id"], message))
            return {"status": status, "message": message}
