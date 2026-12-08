"""Minimal progress log shared by the experiment drivers."""

import time

from .common import now


class Progress:
    def __init__(self, path):
        self.path = path
        self.started = time.monotonic()

    def stage(self, message):
        line = f'{now()} {message}\n'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open('a') as stream:
            stream.write(line)
        print(line, end='', flush=True)

    def elapsed(self):
        return round(time.monotonic() - self.started, 3)
