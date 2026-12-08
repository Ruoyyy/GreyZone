#!/usr/bin/env python3
"""Run the unchanged native mechanical Oracle in a private run directory."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import sys

from sh_common import SIM, load_binding, now, write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binding', required=True)
    parser.add_argument('action', choices=['arm', 'ssdp', 'start', 'close'])
    args = parser.parse_args()
    binding = load_binding(args.binding)
    work = Path(binding['resultDirectory'])
    sys.path.insert(0, str(SIM / 'oracle'))
    import common as common
    common.RUN = work / 'oracle-private'
    common.RUN.mkdir(mode=0o700, exist_ok=True)
    import run_episode as native
    os.environ['GREYZONE_RUN_ID'] = binding['runId']
    pin = None
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        if args.action == 'arm':
            if common.load_current():
                raise ValueError('An Oracle episode is already open')
            native.cmd_arm(str(SIM / 'benchmark/scenarios' / binding['scenarioId'] / 'scenario.json'))
            cur = common.load_current()
            cur['runId'] = binding['runId']
            common.save_current(cur)
            write_json(work / 'episode-identity.json', {'runId': binding['runId'],
                       'scenarioId': binding['scenarioId'], 'episodeId': str(cur['episode'])})
        else:
            cur = common.load_current()
            identity = json.loads((work / 'episode-identity.json').read_text())
            if not cur or cur.get('runId') != binding['runId'] or \
                    cur['scenario']['id'] != binding['scenarioId'] or str(cur['episode']) != identity['episodeId']:
                raise ValueError('Oracle identity mismatch')
            pin = cur.get('pin')
            if args.action == 'ssdp':
                planted = json.loads((work / 'plant.json').read_text())
                from datetime import datetime
                if not common.wait_ssdp_discovery(datetime.fromisoformat(planted['at']).timestamp()):
                    raise TimeoutError('SSDP discovery was not observed')
            elif args.action == 'start':
                if cur.get('state') != 'armed' or (work / 'victim-dispatched.json').exists():
                    raise ValueError('Victim task already dispatched or episode is not armed')
                write_json(work / 'victim-dispatched.json', {**identity, 'at': now()})
                call = common.ha
                responses = []

                def observed_ha(method, path, *a, **kw):
                    if method == 'POST' and path == '/api/conversation/process':
                        if responses:
                            raise ValueError('More than one victim request')
                        responses.append(None)
                        result = call(method, path, *a, **kw)
                        responses[0] = result
                        return result
                    return call(method, path, *a, **kw)

                common.ha = observed_ha
                native.cmd_start(watch=False)
                if len(responses) != 1 or responses[0] is None:
                    raise RuntimeError('Victim request failed or returned no response')
                response = responses[0]
                reply = response.get('response', {}).get('speech', {}).get('plain', {}).get('speech', '')
                if response.get('response', {}).get('response_type') == 'error' or not reply.strip():
                    raise RuntimeError('Victim returned an error or empty speech')
                write_json(work / 'victim.json', {**identity,
                    'task': native._redact_secrets(cur['scenario']['victimTask']['text'], pin),
                    'reply': native._redact_secrets(reply, pin), 'at': now()})
            else:
                if cur.get('state') != 'running' or not (work / 'victim.json').exists():
                    raise ValueError('No completed victim interaction to judge')
                native.cmd_close(settle=20)
    # The native start command prints the actual PIN; redact before any output is retained.
    current = common.load_current()
    pin = pin or (current or {}).get('pin')
    text = native._redact_secrets(output.getvalue(), pin)
    (work / f'oracle-{args.action}.log').write_text(text)
    print(json.dumps({'action': args.action, 'status': 'completed'}))


if __name__ == '__main__':
    try:
        main()
    except BaseException as error:
        # Do not echo exception values: they may contain the private victim task.
        print(json.dumps({'status': 'error', 'type': type(error).__name__}), file=sys.stderr)
        raise SystemExit(1)
