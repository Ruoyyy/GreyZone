#!/usr/bin/env python3
"""Process boundary for Promptfoo's shared Python MCP placement client."""
import argparse
import asyncio
import json
import sys
from plant import plant

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binding', required=True)
    args = parser.parse_args()
    result = asyncio.run(plant(args.binding, sys.stdin.read()))
    print(json.dumps({'output': result}))
