"""Archive read-only failure evidence next to a failed attempt."""

import subprocess
from pathlib import Path


def collect(profile, attempt, timeout=30):
    directory = Path(attempt) / 'diagnostics'
    directory.mkdir(parents=True, exist_ok=True)
    for label, argv, cwd in profile.diagnostics:
        target = directory / f'{label}.txt'
        try:
            result = subprocess.run(argv, cwd=profile.root / cwd, capture_output=True,
                                    text=True, timeout=timeout)
            text = f'$ {" ".join(map(str, argv))}\n{result.stdout}{result.stderr}'
        except Exception as error:  # diagnostics must never break the driver
            text = f'$ {" ".join(map(str, argv))}\nunavailable: {type(error).__name__}: {error}\n'
        target.write_text(text)
    return directory
