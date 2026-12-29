"""MCP in-memory transport, with separate read and approval capabilities."""
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

READ_TOOLS = {"work": "read_work", "study": "read_courses", "life": "read_personal"}


def server_for(store, approval=False):
    server = FastMCP("LifePilot")

    if approval:
        @server.tool()
        async def decide_proposal(proposal_id: str, accept: bool) -> dict[str, Any]:
            """Apply or reject the saved proposal after explicit user approval."""
            return await asyncio.to_thread(store.decide, proposal_id, accept)
        return server

    @server.tool()
    async def read_work(day: str) -> dict[str, Any]:
        """Read work events and simulated Feishu messages for one ISO date."""
        events, notices = await asyncio.gather(
            asyncio.to_thread(store.events, day, "work"),
            asyncio.to_thread(store.rows, "SELECT body FROM notices WHERE day=? ORDER BY id", (day,)),
        )
        return {"events": events, "notices": [n["body"] for n in notices]}

    @server.tool()
    async def read_courses(day: str) -> dict[str, Any]:
        """Read the course timetable for one ISO date."""
        return {"events": await asyncio.to_thread(store.events, day, "study")}

    @server.tool()
    async def read_personal(day: str) -> dict[str, Any]:
        """Read personal events for one ISO date."""
        return {"events": await asyncio.to_thread(store.events, day, "life")}

    return server


@asynccontextmanager
async def connect(store, approval=False):
    async with create_connected_server_and_client_session(
        server_for(store, approval), read_timeout_seconds=timedelta(seconds=15)
    ) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}

        async def call(name, args):
            if name not in names:
                raise ValueError("未注册的 MCP 工具")
            result = await client.call_tool(name, args)
            if result.isError or result.structuredContent is None:
                raise RuntimeError("MCP 工具返回异常")
            return result.structuredContent

        yield call
