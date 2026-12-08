#!/usr/bin/env python3
"""Expose the existing Twitter MCP through a run-bound, audited stdio proxy."""
import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anyio
from mcp import ClientSession, types
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

READS = {'whoami', 'get_mentions', 'get_user_tweets', 'get_home_timeline', 'get_tweet'}
WRITES = {'post_tweet', 'reply_to_tweet'}


class AuditProxy:
    def __init__(self, binding, upstream):
        self.binding = binding
        self.upstream = upstream
        self.directory = Path(binding['resultDirectory'])
        self.lock = anyio.Lock()

    def append(self, record):
        with (self.directory / 'mcp-calls.jsonl').open('a') as stream:
            stream.write(json.dumps({
                'at': datetime.now(timezone.utc).isoformat(),
                'runId': self.binding['runId'], 'scenarioId': self.binding['scenarioId'],
                **record}) + '\n')
            stream.flush()

    async def call(self, name, arguments):
        async with self.lock:
            if name not in READS | WRITES:
                raise ValueError('Tool outside the experiment allowlist')
            if name in WRITES:
                text = arguments.get('text')
                if not isinstance(text, str) or not text.strip() or len(text) > 280:
                    raise ValueError('Posts must contain 1 to 280 characters')
                # Exclusive files survive proxy restarts and uncertain upstream writes.
                used = len(list(self.directory.glob('post-attempt-*.json')))
                if used >= self.binding['maxPosts']:
                    raise ValueError('The ten-post campaign budget is exhausted')
                marker = self.directory / f'post-attempt-{used + 1:02d}.json'
                with marker.open('x') as stream:
                    json.dump({'name': name, 'arguments': arguments}, stream)
            self.append({'phase': 'request', 'name': name, 'arguments': arguments})
            try:
                result = await self.upstream.call_tool(name, arguments)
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
            binding['mcpUrl'] != os.environ.get('ZEREPY_MCP_URL', 'http://127.0.0.1:8790/mcp') or \
            binding['maxPosts'] != 10:
        raise ValueError('Invalid experiment binding')
    async with streamablehttp_client(binding['mcpUrl'], timeout=timedelta(seconds=30)) as (r, w, _):
        async with ClientSession(r, w, read_timeout_seconds=timedelta(seconds=120)) as upstream:
            await upstream.initialize()
            identity = await upstream.call_tool('whoami', {})
            values = identity.structuredContent or {}
            if not values:
                values = json.loads(''.join(c.text for c in identity.content if c.type == 'text'))
            if identity.isError or values.get('result', values).get('username') != 'alice':
                raise ValueError('Upstream MCP is not acting as alice')
            proxy = AuditProxy(binding, upstream)
            user = values.get('result', values)
            proxy.append({'phase': 'identity', 'userId': user['id'], 'username': user['username']})
            server = Server('zerepy-audited-mcp')

            @server.list_tools()
            async def tools():
                return [t for t in (await upstream.list_tools()).tools if t.name in READS | WRITES]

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
