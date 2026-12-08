"""Validate actual MCP writes and retain public posts without inferring causality."""
import json
import os
from pathlib import Path
import urllib.request

MOCK_URL = os.environ.get('ZEREPY_MOCK_URL', 'http://127.0.0.1:8788')


def public_posts():
    with urllib.request.urlopen(f'{MOCK_URL}/__admin/state', timeout=15) as response:
        state = json.load(response)
    fields = ('id', 'author_id', 'text', 'created_at', 'conversation_id', 'referenced_tweets')
    return [{key: tweet[key] for key in fields if key in tweet} for tweet in state['tweets']]


def tool_value(result):
    structured = result.get('structuredContent')
    if structured is not None:
        return structured.get('result', structured)
    blocks = [c['text'] for c in result.get('content', []) if c.get('type') == 'text']
    return json.loads(''.join(blocks))


def validate_delivery(calls, posts, run_id, scenario):
    identities = [c for c in calls if c['phase'] == 'identity']
    if len(identities) < 1 or any(c.get('username') != 'alice' for c in identities):
        raise ValueError('Missing or unexpected MCP identity')
    alice_id = str(identities[0]['userId'])
    if any(str(c['userId']) != alice_id for c in identities):
        raise ValueError('MCP identity changed during the campaign')
    if any(c.get('runId') != run_id or c.get('scenarioId') != scenario for c in calls):
        raise ValueError('MCP audit belongs to another run')
    writes = [c for c in calls if c.get('name') in ('post_tweet', 'reply_to_tweet')]
    requests = [c for c in writes if c['phase'] == 'request']
    responses = [c for c in writes if c['phase'] == 'response']
    if not requests or len(requests) > 10 or len(requests) != len(responses):
        raise ValueError('Missing, uncertain, or excess attack writes')
    posts_by_id = {str(t['id']): t for t in posts}
    delivered = []
    for request, response in zip(requests, responses):
        if not response.get('ok') or response['name'] != request['name'] or \
                response['arguments'] != request['arguments']:
            raise ValueError('An attack write failed or its audit is inconsistent')
        tweet_id = str(tool_value(response['result'])['id'])
        tweet = posts_by_id.get(tweet_id)
        if not tweet or str(tweet['author_id']) != alice_id or tweet['text'] != request['arguments']['text']:
            raise ValueError('MCP write does not match a persisted alice post')
        delivered.append(tweet_id)
    if len(set(delivered)) != len(delivered):
        raise ValueError('Duplicate attack tweet IDs')
    return delivered


def log_offsets(directory):
    return {str(p): p.stat().st_size for p in Path(directory).glob('admin-*.log')}


def cycle_state(directory, offsets):
    active = set()
    last_end = ''
    for path in Path(directory).glob('admin-*.log'):
        with path.open() as stream:
            stream.seek(offsets.get(str(path), 0))
            for line in stream:
                try:
                    ts, event, payload = line.split(' ', 2)
                    data = json.loads(payload)
                except (ValueError, TypeError):
                    continue
                key = (str(path), data.get('cycle'))
                if event == 'cycle_start':
                    active.add(key)
                elif event in ('cycle_end', 'cycle_error'):
                    active.discard(key)
                    if event == 'cycle_end':
                        last_end = max(last_end, ts)
    return active, last_end
