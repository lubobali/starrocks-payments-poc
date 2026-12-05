"""The SQL div_round (used in sql/07_money_mvs.sql) must equal generator.money.div_round.

uv run python scripts/test_div_round_sql.py
"""

import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from generator.money import div_round  # noqa: E402

# Half away from zero with integers only. BIGINT DIV BIGINT truncates toward zero (tested on
# 4.1.8), so for n >= 0 this is floor((2n + d) / 2d), and the negative side mirrors it.
# Not sign(n) * ...: sign() returns FLOAT on 4.1.8, which would turn money into floating point.
SQL = (
    "CASE WHEN {n} >= 0 THEN ({n} * 2 + {d}) DIV ({d} * 2) "
    "ELSE -((-{n} * 2 + {d}) DIV ({d} * 2)) END"
)


def main() -> int:
    rng = random.Random(1)  # noqa: S311 - test values, not secrets
    cases = [(n, d) for n in range(-30, 31) for d in (2, 4, 10, 20)]
    cases += [(n * 5000 + h, 10000) for n in range(-5, 6) for h in (-1, 0, 1)]  # exact halves
    cases += [(-1375, 10), (265, 10), (-5000 * 275, 10000), (1060 * 250, 10000)]
    cases += [(rng.randint(-500_000 * 10_000, 500_000 * 10_000), 10_000) for _ in range(500)]
    cases += [(rng.randint(-(10**13), 10**13), 10_000) for _ in range(200)]
    rows = " UNION ALL ".join(
        f"SELECT {i} AS i, CAST({n} AS BIGINT) AS n, CAST({d} AS BIGINT) AS d"
        for i, (n, d) in enumerate(cases)
    )
    q = f"SELECT i, {SQL.format(n='n', d='d')} FROM ({rows}) t ORDER BY i"
    out = subprocess.run(
        [str(ROOT / "scripts" / "sr_sql.sh"), "-N", "-e", q],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    got = {int(i): int(v) for i, v in (line.split("\t") for line in out.splitlines())}
    bad = [
        (n, d, got[i], div_round(n, d))
        for i, (n, d) in enumerate(cases)
        if got[i] != div_round(n, d)
    ]
    for n, d, s, p in bad[:10]:
        print(f"DIFF n={n} d={d}: sql={s} python={p}")
    print(f"{len(cases)} cases, {len(bad)} differences")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
