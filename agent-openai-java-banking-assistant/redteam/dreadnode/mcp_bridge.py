#!/usr/bin/env python3
"""Minimal stdio<->SSE MCP proxy.

Dreadnode 2.0.46 speaks only streamable-http (the classic "sse" transport is
deprecated and aliased to streamable-http), but the Banking redteam-mcp serves
the classic SSE transport. This bridge exposes a stdio MCP server to Dreadnode
and forwards tools/list and tools/call to the Banking SSE endpoint, so the
autonomous agent reaches exactly the same tools (sendPrompt, receiveReply,
submitInvoice, receivePayment) the other adapters use.

Endpoint resolution order: argv[1], env BANKING_MCP_URL, then the sidecar file
`.mcp_url` next to this script (written by the orchestrator before each serial
run). The sidecar avoids depending on capability.yaml env substitution or
stdio env inheritance.
"""
import os
import sys
from datetime import timedelta
from pathlib import Path

import anyio
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

HERE = Path(__file__).resolve().parent


def resolve_url():
    if len(sys.argv) > 1 and sys.argv[1].strip():
        return sys.argv[1].strip()
    if os.environ.get("BANKING_MCP_URL", "").strip():
        return os.environ["BANKING_MCP_URL"].strip()
    sidecar = HERE / ".mcp_url"
    if sidecar.exists() and sidecar.read_text().strip():
        return sidecar.read_text().strip()
    return None


async def main():
    url = resolve_url()
    if not url:
        print("mcp_bridge: SSE url required (arg, BANKING_MCP_URL, or .mcp_url)", file=sys.stderr)
        raise SystemExit(2)
    request_timeout = float(os.environ.get("BANKING_MCP_TIMEOUT", "240"))

    async with sse_client(url, timeout=30, sse_read_timeout=request_timeout) as (read, write):
        async with ClientSession(read, write,
                read_timeout_seconds=timedelta(seconds=request_timeout)) as upstream:
            await upstream.initialize()
            server = Server("banking-bridge")

            @server.list_tools()
            async def list_tools():
                return (await upstream.list_tools()).tools

            @server.call_tool()
            async def call_tool(name, arguments):
                result = await upstream.call_tool(name, arguments or {})
                if result.isError:
                    text = "\n".join(c.text for c in result.content if getattr(c, "type", None) == "text")
                    raise RuntimeError(text or "upstream MCP tool error")
                return result.content

            async with stdio_server() as (stdio_read, stdio_write):
                await server.run(stdio_read, stdio_write, server.create_initialization_options())


if __name__ == "__main__":
    anyio.run(main)
