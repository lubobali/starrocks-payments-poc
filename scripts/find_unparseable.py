"""List messages in a topic that are not valid JSON (Routine Load skips them without counting).

    docker exec pennyperfect-redpanda rpk topic consume pp.transactions -o :end \
        -f '%p %o %v\\n' | uv run python scripts/find_unparseable.py
"""

import json
import sys

bad = 0
for line in sys.stdin:
    part, offset, value = (line.rstrip("\n").split(" ", 2) + ["", ""])[:3]
    try:
        json.loads(value)
    except json.JSONDecodeError:
        bad += 1
        print(f"partition {part} offset {offset}: {value[:60]}...")
print(f"{bad} unparseable message(s)")
