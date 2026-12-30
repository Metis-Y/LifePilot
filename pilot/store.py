"""A small transactional store shared by the web app and the MCP server."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from uuid import uuid4

from redis.exceptions import RedisError

from . import affairs
from .config import REDIS_PREFIX, connect_pg
from .context_cache import ContextCache, Snapshot, validate_tool_links
from .seed import fixtures
from .student import seed_student


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def uid():
    return uuid4().hex


def preference_key(body):
    return "".join(body.casefold().split()).rstrip("。.!！")


def context_message(row):
    """Map existing SQL rows to native messages without leaking UI metadata."""
    meta = json.loads(row["meta"])
    message = {"id": row["id"], "role": row["role"], "content": row["body"]}
    for key in ("tool_calls", "tool_call_id"):
        if key in meta:
            message[key] = meta[key]
    return message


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
                """CREATE TABLE IF NOT EXISTS task_runs(
                    id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, question TEXT NOT NULL,
                    today TEXT NOT NULL, model TEXT NOT NULL, status TEXT NOT NULL, waiting TEXT)""",
                """CREATE UNIQUE INDEX IF NOT EXISTS one_open_run ON task_runs(thread_id)
                   WHERE status IN ('running','waiting')""",
                *affairs.DDL,
            ]:
                q(statement)
            q("INSERT INTO instance VALUES ('cache_id',?) ON CONFLICT(name) DO NOTHING", (uid(),))
            self.cache_id = q("SELECT value FROM instance WHERE name='cache_id'").fetchone()["value"]
            earliest = q("SELECT MIN(day) AS day FROM events").fetchone()["day"]
            if earliest:
                first = date.fromisoformat(earliest)
            else:
                first = first or date.today()
                events, notes, memories = fixtures(first)
                q("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,0)", events, many=True)
                q("INSERT INTO notices VALUES (?,?,?)", notes, many=True)
                q("INSERT INTO memories VALUES (?,?,?,NULL)", memories, many=True)
            changed = seed_student(q, first)
        if changed and self.cache is not None:
            try:
                self.cache.delete(*(self._event_key(day, role) for day, role in changed))
            except RedisError:
                pass  # Existing calendar entries expire within five minutes.
        if dsn:
            from .checkpoints import setup_postgres
            setup_postgres(dsn)
        self.context_cache = ContextCache(cache, self.cache_id) if cache is not None else None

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

    def reserve_reads(self, run_id, task_id, limit, requested):
        """Claim consecutive slots under one row lock, including attempts lost before checkpoint."""
        if requested < 1:
            return range(0)
        with self.tx() as q:
            row = q("""INSERT INTO read_budgets(run_id,task_id,used) VALUES(?,?,1)
                       ON CONFLICT(run_id,task_id) DO UPDATE SET used=read_budgets.used+1
                       WHERE read_budgets.used < ? RETURNING used""", (run_id, task_id, limit)).fetchone()
            if not row:
                return range(0)
            first = row["used"]
            last = min(limit, first + requested - 1)
            if last > first:
                q("UPDATE read_budgets SET used=? WHERE run_id=? AND task_id=?", (last, run_id, task_id))
            return range(first, last + 1)

    def save_preference(self, body, embedding=None, *, replace=None):
        """Serialize short writes and compare the original text again after model review."""
        body = body.strip()
        key = preference_key(body)
        if not key or len(body) > 400:
            raise ValueError("偏好为空或过长")
        with self.tx() as q:
            if self.dsn:
                q("SELECT value FROM instance WHERE name='cache_id' FOR UPDATE")
            for row in q("SELECT id,body FROM memories WHERE kind='semantic'").fetchall():
                if preference_key(row["body"]) == key:
                    return {"status": "duplicate", "id": row["id"]}
            if replace:
                updated = q("""UPDATE memories SET body=?,embedding=?
                               WHERE id=? AND kind='semantic' AND body=?""",
                            (body, embedding, replace["id"], replace["body"]))
                if updated.rowcount != 1:
                    return {"status": "uncertain"}
                return {"status": "updated", "id": replace["id"]}
            key_id = uid()
            q("INSERT INTO memories VALUES(?,'semantic',?,?)", (key_id, body, embedding))
            return {"status": "added", "id": key_id}

    def _event_key(self, day, domain):
        return f"{REDIS_PREFIX}{self.cache_id}:v1:{domain}:{day}"

    def events(self, day, domain=None):
        # Cache only immutable fixture data. Work and all-domain reads must reflect approvals immediately.
        cached = self.cache is not None and domain in ("study", "life")
        if cached:
            key = self._event_key(day, domain)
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

    def begin_run(self, run_id, thread, question, today, model):
        with self.tx() as q:
            created = q("""INSERT INTO task_runs VALUES(?,?,?,?,?,'running',NULL)
                           ON CONFLICT DO NOTHING""", (run_id, thread, question, today, model))
            if not created.rowcount:
                raise ValueError("会话有未完成的任务，请继续或结束该任务")

    def open_runs(self, thread=None):
        rows = self.rows("""SELECT * FROM task_runs WHERE status IN ('running','waiting')"""
                         + (" AND thread_id=?" if thread else ""), (thread,) if thread else ())
        for row in rows:
            if row["waiting"]:
                row["waiting"] = json.loads(row["waiting"])
        return rows

    def set_run_status(self, run_id, status, waiting=None):
        with self.tx() as q:
            if status == "cancelled":
                q("DELETE FROM read_budgets WHERE run_id=?", (run_id,))
            return q("""UPDATE task_runs SET status=?,waiting=?
                        WHERE id=? AND status IN ('running','waiting')""",
                     (status, dump(waiting) if waiting else None, run_id)).rowcount == 1

    def history(self, thread):
        rows = self.rows("SELECT * FROM messages WHERE thread_id=? ORDER BY id", (thread,))
        proposals = {p["id"]: p["status"] for p in self.rows(
            "SELECT id,status FROM proposals WHERE thread_id=?", (thread,))}
        visible = []
        for row in rows:
            meta = row["meta"] = json.loads(row["meta"])
            if row["role"] == "tool" or "tool_calls" in meta:
                continue
            if meta.get("proposal"):
                meta["proposal"]["status"] = proposals[meta["proposal"]["id"]]
            visible.append(row)
        return visible

    def _load_context(self, thread):
        with self.tx(write=False) as q:
            info = q("""SELECT t.summary, t.cursor, p.payload FROM threads t
                        LEFT JOIN proposals p ON p.thread_id=t.id AND p.status='pending'
                        WHERE t.id=?""", (thread,)).fetchone()
            if not info:
                return None
            rows = q("SELECT id,role,body,meta FROM messages WHERE thread_id=? AND id>? ORDER BY id",
                     (thread, info["cursor"])).fetchall()
        return Snapshot(thread=thread, summary=info["summary"], cursor=info["cursor"],
                        messages=[context_message(row) for row in rows],
                        pending=json.loads(info["payload"]) if info["payload"] else None)

    def context(self, thread):
        data = (self.context_cache.read(thread, self._load_context)
                if self.context_cache else self._load_context(thread))
        return (data.summary, data.messages, data.pending) if data else ("", [], None)

    def save_turn(self, thread, question, reply, meta, change, summary, cursor, tool_messages=()):
        validate_tool_links(tool_messages)
        # A general analysis plan can be read-only. Only a new proposal replaces an old one.
        replace_pending = bool(change)
        with self.tx() as q:
            if meta.get("run_id"):
                # One commit covers the run, the entire tool exchange and any proposal.
                changed = q("""UPDATE task_runs SET status=?,waiting=NULL WHERE id=? AND thread_id=?
                               AND status IN ('running','waiting')""",
                            (meta["status"], meta["run_id"], thread))
                if not changed.rowcount:
                    return False
                q("DELETE FROM read_budgets WHERE run_id=?", (meta["run_id"],))
            created = q("INSERT INTO threads(id,title) VALUES(?,?) ON CONFLICT(id) DO NOTHING",
                        (thread, question[:28])).rowcount == 1
            if cursor:
                q("UPDATE threads SET summary=?,cursor=? WHERE id=?", (summary, cursor, thread))
            if replace_pending:
                q("UPDATE proposals SET status='stale' WHERE thread_id=? AND status='pending'", (thread,))
            if change:
                pid = uid()
                q("INSERT INTO proposals VALUES(?,?,?,'pending')", (pid, thread, dump(change)))
                meta["proposal"] = dict(change, id=pid, status="pending")
            records = [(thread, "user", question, "{}")]
            for item in tool_messages:
                links = {k: item[k] for k in ("tool_calls", "tool_call_id") if k in item}
                records.append((thread, item["role"], item["content"], dump(links)))
            records.append((thread, "assistant", reply, dump(meta)))
            placeholders = ",".join(["(?,?,?,?)"] * len(records))
            rows = q(f"""INSERT INTO messages(thread_id,role,body,meta) VALUES {placeholders}
                         RETURNING id,role,body,meta""",
                     tuple(v for record in records for v in record)).fetchall()
        if self.context_cache:
            messages = sorted((context_message(r) for r in rows), key=lambda r: r["id"])
            self.context_cache.append(thread, messages, created=created, cursor=cursor,
                                      summary=summary, replace_pending=replace_pending, pending=change)
        return True

    def decide(self, pid, accept):
        with self.tx() as q:
            status = "accepted" if accept else "cancelled"
            row = q("""UPDATE proposals SET status=? WHERE id=? AND status='pending'
                       RETURNING thread_id,payload""", (status, pid)).fetchone()
            if not row:
                return {"status": "expired", "message": "方案已处理或被替换，请刷新会话。"}
            p = json.loads(row["payload"])
            message = "已取消，原日程保持不变。"
            if p.get("kind") == "todo":
                message = "已取消，待办保持不变。"
                if accept:
                    if self.dsn:
                        q("SELECT value FROM instance WHERE name='cache_id' FOR UPDATE")
                    if affairs.apply_todo(q, p, uid()):
                        message = f"已执行{p['label']}「{p['title']}」。"
                    else:
                        q("UPDATE proposals SET status='stale' WHERE id=?", (pid,))
                        status, message = "stale", "待办已变化或已存在，请重新查询。"
            elif accept:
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
            saved = q("""INSERT INTO messages(thread_id,role,body,meta) VALUES(?,'assistant',?,'{}')
                         RETURNING id,role,body,meta""", (row["thread_id"], message)).fetchone()
        if self.context_cache:
            self.context_cache.append(row["thread_id"], [context_message(saved)], replace_pending=True)
        return {"status": status, "message": message}
