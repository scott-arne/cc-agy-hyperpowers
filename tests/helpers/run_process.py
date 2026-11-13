"""Run runner._run_process on a fake agy and print the outcome as JSON.

Used by the signal tests, which must deliver SIGINT/SIGTERM to a separate
wrapper process rather than to pytest itself.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])

from agy_hp import runner

outcome = runner._run_process([sys.argv[3]], Path.cwd(), Path(sys.argv[2]), 60.0)
print(  # noqa: T201 - the parent test reads this line from stdout
    json.dumps(
        {
            "returncode": outcome.returncode,
            "timed_out": outcome.timed_out,
            "signal": outcome.signal_received,
        }
    )
)
