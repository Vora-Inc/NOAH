"""Above-the-line streak deposit start day (decided Dec 19, 2026).

The rule turns on by itself on the first scoring day this code scores, and that
day is written into the day's fixture as ``pointsAnyDepositStreakFromDay``.
Later days read the start day back from the earlier recorded fixtures, so every
replay uses the same start day and days scored before it keep V2.3. A fixture
without the field (every day scored before this code) keeps V2.3.
"""

import json
import re
from pathlib import Path

FIELD = "pointsAnyDepositStreakFromDay"
_NAME = re.compile(r"day-(\d+)\.fixture\.json\Z")


def validate(value):
    if type(value) is not int or value < 0 or value > 2**53 - 1:
        raise ValueError("any-deposit streak start day must be a whole day")
    return value


def recorded_start(record_dir, day):
    """The start day recorded by an earlier day, else ``day`` itself."""
    starts = []
    if record_dir:
        root = Path(record_dir)
        if root.is_dir():
            for path in root.glob("day-*.fixture.json"):
                match = _NAME.match(path.name)
                if match is None or int(match.group(1)) >= day:
                    continue
                try:
                    saved = json.loads(path.read_text())
                except (OSError, ValueError):
                    continue
                if isinstance(saved, dict) and FIELD in saved:
                    starts.append(validate(saved[FIELD]))
    return min(starts) if starts else day
