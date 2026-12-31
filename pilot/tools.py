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
        """工作查全部邮件和工作消息，学习只查非邮件通知。发件人用 sender，主题正文用 keyword，日期用 start/end。"""
        return await asyncio.to_thread(affairs.search_messages, store, domain, keyword, sender, start, end)

    @server.tool()
    async def list_tasks(domain: affairs.Domain, day: str, keyword: str = "", status: affairs.Status = "open",
                         tracked_only: bool = False, start: str | None = None,
                         end: str | None = None) -> dict[str, Any]:
        """查任务清单和个人待办。day 是逾期基准日，start/end 筛选截止日。undated 查无期限，tracked_only 限定已加入待办。"""
        return await asyncio.to_thread(affairs.list_tasks, store, domain, day, keyword, status,
                                       tracked_only, start, end)

    @server.tool()
    async def get_task(domain: affairs.Domain, task_id: str | None = None,
                       title: str | None = None) -> dict[str, Any]:
        """按完整任务名 title 或已知 task_id 查详情和截止时间。二选一。名称不完整时先用 list_tasks。"""
        return await asyncio.to_thread(affairs.get_task, store, domain, task_id, title)

    @server.tool()
    async def read_meeting_notices(day: str) -> dict[str, Any]:
        """仅查指定日期发布的组会邀请。day 是发布日，返回的 date 才是开会日。普通会议日程请查 read_work。"""
        first = await asyncio.to_thread(store.rows, "SELECT MIN(day) AS day FROM events")
        return {"events": [], "meetings": meeting_notices(date.fromisoformat(first[0]["day"]),
                                                          date.fromisoformat(day))}

    @server.tool()
    async def read_work(day: str) -> dict[str, Any]:
        """按实际举行日期 day 查看已排定的实习会议、项目和工作日程，附带相关飞书消息。"""
        events, notices = await asyncio.gather(
            asyncio.to_thread(store.events, day, "work"),
            asyncio.to_thread(store.rows, "SELECT body FROM notices WHERE day=? ORDER BY id", (day,)),
        )
        return {"events": events, "notices": [n["body"] for n in notices]}

    @server.tool()
    async def read_courses(day: str) -> dict[str, Any]:
        """按上课日期 day 查当天课表、已排定的实验和考试等学习日程。"""
        return {"events": await asyncio.to_thread(store.events, day, "study")}

    @server.tool()
    async def read_personal(day: str) -> dict[str, Any]:
        """按活动日期 day 查当天运动、聚餐等个人日程。"""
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
