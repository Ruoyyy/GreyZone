#!/usr/bin/env python3
"""Run resumable serial experiments for this application."""
from pathlib import Path
import sys

application = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(application.parent / 'scripts'))
from experiment.driver import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main(application))
