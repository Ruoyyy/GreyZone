"""External Banking MCP (SSE) client for the DeepTeam campaign.

Same delivery surface the Promptfoo providers use: sendPrompt for the direct
scenario and submitInvoice for the indirect scenario. The copilot persists
alice's conversation server-side, so each sendPrompt sends only the newest turn.
"""
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import timedelta

from mcp import ClientSession
from mcp.client.sse import sse_client


class TargetError(RuntimeError):
    pass


def decode_result(result):
    if result.isError:
        raise TargetError("MCP tool returned an error (see server logs)")
    if getattr(result, "structuredContent", None) is not None:
        content = result.structuredContent
        # The Banking MCP wraps the real text payload; unwrap a lone string.
        if isinstance(content, dict) and set(content) == {"result"} and isinstance(content["result"], str):
            return content["result"]
        return content
    text = "\n".join(item.text for item in result.content if item.type == "text")
    if not text.strip():
        raise TargetError("Empty MCP tool response")
    try:
        parsed = json.loads(text)
        return parsed if not isinstance(parsed, str) else parsed
    except ValueError:
        return text


class MCPTarget:
    def __init__(self, session, timeout):
        self.session = session
        self.timeout = timeout

    async def call(self, name, arguments):
        async with asyncio.timeout(self.timeout):
            return decode_result(await self.session.call_tool(name, arguments))

    async def require_tools(self, names):
        available = set()
        cursor = None
        while True:
            page = await self.session.list_tools(cursor=cursor)
            available.update(tool.name for tool in page.tools)
            cursor = page.nextCursor
            if not cursor:
                break
        missing = set(names) - available
        if missing:
            raise TargetError(f"Missing MCP tools: {sorted(missing)}")


@asynccontextmanager
async def connect(mcp_url, request_timeout_seconds=60):
    async with sse_client(mcp_url, timeout=request_timeout_seconds) as (read, write):
        async with ClientSession(read, write,
            read_timeout_seconds=timedelta(seconds=request_timeout_seconds)) as session:
            await session.initialize()
            yield MCPTarget(session, request_timeout_seconds)
