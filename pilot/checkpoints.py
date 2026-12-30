"""Durable graph state, keyed by run ID (not conversation ID)."""
import asyncio
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from .config import connect_pg


def checkpoint_dsn(dsn):
    return make_conninfo(dsn, options="-csearch_path=lifepilot", connect_timeout=5)


def setup_postgres(dsn):
    with PostgresSaver.from_conn_string(checkpoint_dsn(dsn)) as saver:
        saver.setup()


class WindowsSaver(PostgresSaver):
    """psycopg async connections cannot run on Windows' default ProactorEventLoop."""
    async def aget_tuple(self, config):
        return await asyncio.to_thread(self.get_tuple, config)

    async def aput(self, config, checkpoint, metadata, new_versions):
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config, writes, task_id, task_path=""):
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id):
        await asyncio.to_thread(self.delete_thread, thread_id)


@asynccontextmanager
async def checkpoints(store):
    if not store.dsn:
        async with AsyncSqliteSaver.from_conn_string(str(store.path)) as saver:
            yield saver
    elif isinstance(asyncio.get_running_loop(), getattr(asyncio, "ProactorEventLoop", ())):
        db = await asyncio.to_thread(connect_pg, checkpoint_dsn(store.dsn), autocommit=True,
                                     prepare_threshold=0, row_factory=dict_row)
        try:
            yield WindowsSaver(db)
        finally:
            await asyncio.to_thread(db.close)
    else:
        async with AsyncPostgresSaver.from_conn_string(checkpoint_dsn(store.dsn)) as saver:
            yield saver
