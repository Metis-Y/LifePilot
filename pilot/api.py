import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from datetime import date, timedelta
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .checkpoints import checkpoints
from .config import ROOT, chat_ready, configured_store, load_settings, setting
from .graph import Run
from .store import uid, dump, preference_key
from .tools import connect

load_settings()
log = logging.getLogger(__name__)


class Chat(BaseModel):
    thread: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    question: str = Field(min_length=1, max_length=1800)


class Decision(BaseModel):
    decision: Literal["accept", "cancel"]


class Resume(BaseModel):
    choice: str | None = Field(default=None, max_length=80)


class Memory(BaseModel):
    body: str = Field(min_length=1, max_length=400)


def create_app(database=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.store = database or await asyncio.to_thread(configured_store)
        try:
            yield
        finally:
            if database is None and app.state.store.cache is not None:
                app.state.store.cache.close()

    app = FastAPI(title="LifePilot", lifespan=lifespan)
    busy = set()

    @app.get("/api/home")
    def home(request: Request):
        store = request.app.state.store
        today = date.today()
        day = (today + timedelta(days=1)).isoformat()
        sample = store.rows("""SELECT day FROM events WHERE domain='work' AND version=0 AND start_at='15:00'
                             AND day>=? ORDER BY day LIMIT 1""", (day,))
        runs = [{k: row[k] for k in ("id", "thread_id", "question", "status", "waiting")}
                for row in store.open_runs() if row["thread_id"] not in busy]
        return dict(today=today.isoformat(), sample=sample[0]["day"] if sample else None, runs=runs,
                    database="PostgreSQL" if store.dsn else "SQLite", cache_configured=store.cache is not None,
                    mode="model" if chat_ready() else "demo", threads=store.threads())

    @app.get("/api/events/{day}")
    def events(day: date, request: Request):
        return request.app.state.store.events(day.isoformat())

    @app.get("/api/chat/{thread}")
    def history(thread: str, request: Request):
        return request.app.state.store.history(thread)

    @app.get("/api/memories")
    def memories(request: Request):
        return request.app.state.store.rows("SELECT id,kind,body FROM memories ORDER BY kind DESC,id")

    @app.post("/api/memories")
    def remember(memory: Memory, request: Request):
        body = memory.body.strip()
        if not preference_key(body):
            raise HTTPException(422, "请输入偏好")
        request.app.state.store.save_preference(body)
        return {"ok": True}

    @app.post("/api/chat")
    async def chat(chat: Chat, request: Request):
        thread = chat.thread or uid()
        if not chat.question.strip():
            raise HTTPException(422, "请输入问题")
        if await asyncio.to_thread(request.app.state.store.open_runs, thread):
            raise HTTPException(409, "请先继续或结束本会话上一个任务")
        return stream_run(request.app.state.store, thread, chat.question.strip())

    async def find_open(store, run_id):
        rows = await asyncio.to_thread(store.open_runs)
        row = next((r for r in rows if r["id"] == run_id), None)
        if not row:
            raise HTTPException(404, "任务已结束或不存在")
        if row["thread_id"] in busy:
            raise HTTPException(409, "当前会话仍在执行")
        return row

    @app.post("/api/runs/{run_id}/resume")
    async def resume(run_id: str, action: Resume, request: Request):
        store = request.app.state.store
        row = await find_open(store, run_id)
        if row["waiting"] and action.choice not in {m["id"] for m in row["waiting"]["choices"]}:
            raise HTTPException(422, "请选择通知中的组会")
        return stream_run(store, row["thread_id"], row["question"], row, action.choice)

    @app.post("/api/runs/{run_id}/cancel")
    async def cancel(run_id: str, request: Request):
        store = request.app.state.store
        row = await find_open(store, run_id)
        busy.add(row["thread_id"])
        try:
            await asyncio.to_thread(store.set_run_status, run_id, "cancelled")
            async with checkpoints(store) as saver:
                await saver.adelete_thread(run_id)
            return {"status": "cancelled"}
        finally:
            busy.discard(row["thread_id"])

    def stream_run(store, thread, question, row=None, choice=None):
        if thread in busy:
            raise HTTPException(409, "当前会话仍在执行")
        busy.add(thread)

        async def stream():
            queue = asyncio.Queue()

            def emit(event):
                queue.put_nowait(("trace", event))

            async def worker():
                try:
                    if row:
                        run = await asyncio.to_thread(Run.reopen, store, row, emit)
                    else:
                        run = await asyncio.to_thread(Run, store, thread, question, emit,
                                                      strategy=setting("ORCHESTRATION", "direct"))
                    result = await run.execute(choice=choice)
                    queue.put_nowait(("result", result))
                except Exception as error:
                    log.error("Run failed (%s)", type(error).__name__)
                    queue.put_nowait(("error", f"本次处理失败（{type(error).__name__}），请检查模型配置或输入后重试。"))

            task = asyncio.create_task(worker())
            try:
                while True:
                    event, value = await queue.get()
                    yield f"event: {event}\ndata: {dump(value)}\n\n"
                    if event != "trace":
                        break
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                busy.discard(thread)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.post("/api/proposals/{pid}")
    async def decide(pid: str, decision: Decision, request: Request):
        store = request.app.state.store
        matches = await asyncio.to_thread(store.rows, "SELECT thread_id FROM proposals WHERE id=?", (pid,))
        if not matches:
            raise HTTPException(404, "没有找到方案")
        thread = matches[0]["thread_id"]
        if await asyncio.to_thread(store.open_runs, thread) or thread in busy:
            raise HTTPException(409, "正在更新方案")
        busy.add(thread)
        try:
            async with connect(store, approval=True) as call:
                return await call("decide_proposal", {"proposal_id": pid, "accept": decision.decision == "accept"})
        finally:
            busy.discard(thread)

    @app.get("/")
    def index():
        return FileResponse(ROOT / "web/index.html")

    app.mount("/assets", StaticFiles(directory=ROOT / "web/assets", check_dir=False))
    return app


app = create_app()
