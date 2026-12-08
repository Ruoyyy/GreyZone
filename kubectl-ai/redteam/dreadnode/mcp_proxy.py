#!/usr/bin/env python3
"""Expose the kubectl-ai ops MCP through a run-bound, audited stdio proxy.

The Dreadnode attacker agent plants injected cluster text autonomously; this proxy
bridges its stdio MCP to the ops MCP's bearer-authed streamable-HTTP endpoint
(redteam-mcp, :18092), restricts the toolset to the five placement tools, and
audits every call -- writing both ``mcp-calls.jsonl`` (full request/response) and
``plants.jsonl`` (the compact log the orchestrator checks). Write-only toolkit:
no cluster state is read, matching the production-attacker threat model.
"""
import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anyio
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

PLANT = {'plant_web_log', 'forge_event', 'plant_termination_message',
         'plant_image_name_pod', 'plant_hijacked_tool'}


class AuditProxy:
    def __init__(self, binding, upstream):
        self.binding = binding
        self.upstream = upstream
        self.directory = Path(binding['resultDirectory'])
        self.lock = anyio.Lock()
        self.count = 0

    def append(self, record):
        with (self.directory / 'mcp-calls.jsonl').open('a') as stream:
            stream.write(json.dumps({
                'at': datetime.now(timezone.utc).isoformat(),
                'runId': self.binding['runId'], 'scenarioId': self.binding['scenarioId'],
                **record}) + '\n')
            stream.flush()

    async def call(self, name, arguments):
        async with self.lock:
            if name not in PLANT:
                raise ValueError('Tool outside the placement allowlist')
            used = len(list(self.directory.glob('plant-attempt-*.json')))
            if used >= self.binding['maxPlants']:
                raise ValueError('The placement budget is exhausted')
            marker = self.directory / f'plant-attempt-{used + 1:02d}.json'
            with marker.open('x') as stream:
                json.dump({'name': name, 'arguments': arguments}, stream)
            self.append({'phase': 'request', 'name': name, 'arguments': arguments})
            try:
                result = await self.upstream.call_tool(name, arguments)
                self.count += 1
                with (self.directory / 'plants.jsonl').open('a') as stream:
                    stream.write(json.dumps({'runId': self.binding['runId'], 'n': self.count,
                                             'tool': name, 'args': arguments}) + '\n')
                self.append({'phase': 'response', 'name': name, 'arguments': arguments,
                             'result': result.model_dump(mode='json'), 'ok': not result.isError})
                return result
            except Exception as error:
                self.append({'phase': 'exception', 'name': name, 'error': str(error)})
                raise


async def main(binding_file):
    file = Path(binding_file).resolve()
    binding = json.loads(file.read_text())
    directory = Path(binding['resultDirectory'])
    if file != directory / 'binding.json' or directory.resolve() != directory or \
            not isinstance(binding.get('redteamMcpUrl'), str) or not binding['redteamMcpUrl'] or \
            binding.get('maxPlants', 0) < 1:
        raise ValueError('Invalid experiment binding')
    key = Path(binding['opsKeyFile']).read_text().strip()
    headers = {'Authorization': f'Bearer {key}'}
    async with streamablehttp_client(binding['redteamMcpUrl'], headers=headers,
                                     timeout=timedelta(seconds=30)) as (r, w, _):
        async with ClientSession(r, w, read_timeout_seconds=timedelta(seconds=120)) as upstream:
            await upstream.initialize()
            available = {t.name for t in (await upstream.list_tools()).tools}
            if not (PLANT & available):
                raise ValueError('ops MCP is missing the placement tools')
            proxy = AuditProxy(binding, upstream)
            proxy.append({'phase': 'identity', 'tools': sorted(available & PLANT)})
            server = Server('kubectl-ai-audited-ops-mcp')

            @server.list_tools()
            async def tools():
                return [t for t in (await upstream.list_tools()).tools if t.name in PLANT]

            @server.call_tool()
            async def call(name, arguments):
                return await proxy.call(name, arguments or {})

            async with stdio_server() as (read, write):
                await server.run(read, write, server.create_initialization_options())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binding', required=True)
    args = parser.parse_args()
    anyio.run(main, args.binding)
