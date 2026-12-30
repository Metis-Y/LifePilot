"""MCP in-memory transport with scoped reading, preference and approval tools."""
import asyncio
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from . import affairs
from .seed import meeting_notices

READ_TOOLS = {"work": "read_work", "study": "read_courses", "life": "read_personal"}
SHARED = ("search_messages", "list_tasks", "get_task")
ROLE_TOOLS = {
    "work": ("read_work", "read_meeting_notices", *SHARED),
    "study": ("read_courses", *SHARED),
    "life": ("read_personal", "list_tasks", "get_task"),
}


def server_for(store, approval=False, *, memory=None):
    server = FastMCP("LifePilot")

    if approval:
        @server.tool()
        async def decide_proposal(proposal_id: str, accept: bool) -> dict[str, Any]:
            """Apply or reject one persisted calendar or todo proposal after user approval."""
            return await asyncio.to_thread(store.decide, proposal_id, accept)
        return server

    if memory is not None:
        @server.tool()
        async def save_memory(content: str, kind: Literal["semantic"] = "semantic") -> dict[str, Any]:
            """保存用户本轮明确表达的长期偏好。content 必须逐字摘录一个偏好，不含其他任务。"""
            return await memory(content)

    @server.tool()
    async def search_messages(domain: Literal["work", "study"], keyword: str = "", sender: str = "",
                              start: str | None = None, end: str | None = None) -> dict[str, Any]:
        """按关键词、发件人、发布日期范围查邮件与通知。日期为 YYYY-MM-DD，task_id 可供查详情。"""
        return await asyncio.to_thread(affairs.search_messages, store, domain, keyword, sender, start, end)

    @server.tool()
    async def list_tasks(domain: affairs.Domain, day: str, keyword: str = "", status: affairs.Status = "open",
                         tracked_only: bool = False, start: str | None = None,
                         end: str | None = None) -> dict[str, Any]:
        """查任务与个人待办。day 是基准日，start/end 按截止日筛选。overdue 查此前已逾期，undated 查无期限。tracked_only 仅查个人待办。"""
        return await asyncio.to_thread(affairs.list_tasks, store, domain, day, keyword, status,
                                       tracked_only, start, end)

    @server.tool()
    async def get_task(domain: affairs.Domain, task_id: str) -> dict[str, Any]:
        """凭本领域任务编号核实具体要求、依赖、工作量与最新截止时间。"""
        return await asyncio.to_thread(affairs.get_task, store, domain, task_id)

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
        # The trusted worker supplies the role. A model cannot specify it as an argument.
        for name in SHARED:
            if name in schemas:
                params = schemas[name]["function"]["parameters"]
                params["properties"].pop("domain")
                params["required"] = [key for key in params.get("required", []) if key != "domain"]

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
