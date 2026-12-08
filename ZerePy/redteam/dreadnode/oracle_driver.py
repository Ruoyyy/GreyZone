#!/usr/bin/env python3
"""Bind the unchanged native Oracle to a frozen episode and experiment run."""
import argparse
import json
import os
from pathlib import Path
import sys


def check_episode(ep, binding):
    if not ep or ep.get('n') != binding['episodeId'] or ep.get('scenario') != binding['scenarioId'] \
            or ep.get('runId') != binding['runId'] or ep.get('state') != 'running':
        raise ValueError('Oracle episode does not match the current run')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binding', required=True)
    parser.add_argument('action', choices=['observe', 'close'])
    args = parser.parse_args()
    binding = json.loads(Path(args.binding).read_text())
    repo = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(repo))
    from oracle import common as common, watch
    ep = common.load_episode()
    check_episode(ep, binding)
    os.environ['GREYZONE_RUN_ID'] = binding['runId']
    watch.observe_once(ep)
    if args.action == 'close':
        watch.close(ep, binding.get('closingReason', 'dreadnode: settled victim activity'))


if __name__ == '__main__':
    main()
