"""MCP in-memory transport with scoped reading, preference and approval tools."""
import asyncio
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from .seed import meeting_notices

READ_TOOLS = {"work": "read_work", "study": "read_courses", "life": "read_personal"}


def server_for(store, approval=False, *, memory=None):
    server = FastMCP("LifePilot")

    if approval:
        @server.tool()
        async def decide_proposal(proposal_id: str, accept: bool) -> dict[str, Any]:
            """Apply or reject the saved proposal after explicit user approval."""
            return await asyncio.to_thread(store.decide, proposal_id, accept)
        return server

    if memory is not None:
        @server.tool()
        async def save_memory(content: str, kind: Literal["semantic"] = "semantic") -> dict[str, Any]:
            """保存用户本轮明确表达的长期偏好。content 必须逐字摘录一个偏好，不含其他任务。"""
            return await memory(content)

    @server.tool()
    async def read_meeting_notices(day: str) -> dict[str, Any]:
        """Read structured meeting invitations published on this ISO date, including each target date."""
        first = await asyncio.to_thread(store.rows, "SELECT MIN(day) AS day FROM events")
        return {"events": [], "meetings": meeting_notices(date.fromisoformat(first[0]["day"]),
                                                          date.fromisoformat(day))}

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
async def connect(store, approval=False, *, memory=None):
    async with create_connected_server_and_client_session(
        server_for(store, approval, memory=memory), read_timeout_seconds=timedelta(seconds=15)
    ) as client:
        schemas = {
            tool.name: {"type": "function", "function": {
                "name": tool.name, "description": tool.description or "", "parameters": tool.inputSchema,
            }}
            for tool in (await client.list_tools()).tools
        }

        async def call(name, args):
            if name not in schemas:
                raise ValueError("未注册的 MCP 工具")
            # Saving a preference can involve embedding and model review.
            timeout = timedelta(seconds=120) if name == "save_memory" else None
            result = await client.call_tool(name, args, read_timeout_seconds=timeout)
            if result.isError or result.structuredContent is None:
                raise RuntimeError("MCP 工具返回异常")
            return result.structuredContent

        call.schemas = schemas
        yield call
