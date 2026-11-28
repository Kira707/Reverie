"""Quick CSV profiling helper mounted by the data-analysis-report skill."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path


def profile_csv(path: str) -> dict[str, object]:
    fp = Path(path)
    with fp.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh)
        cols = list(reader.fieldnames or [])
        rows = list(reader)
    nulls = {c: sum(1 for r in rows if not (r.get(c) or "").strip()) for c in cols}
    return {"file": fp.name, "rows": len(rows), "columns": cols, "null_counts": nulls}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: python profile_csv.py <path-to-csv>")
    print(json.dumps(profile_csv(sys.argv[1]), ensure_ascii=False, indent=2))
