"""Command line helpers for sampling, saving, export, and checks."""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from db import select_visible_comments  # noqa: E402


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    command = sys.argv[1]
    if command == "select":
        pool = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
        hot, latest, notes = select_visible_comments(pool, datetime.now().astimezone())
        print(
            json.dumps(
                {
                    "hot_ids": [item.get("comment_id") for item in hot],
                    "latest_ids": [item.get("comment_id") for item in latest],
                    "notes": notes,
                },
                ensure_ascii=False,
            )
        )
        return
    raise SystemExit(f"unknown command: {command}")


if __name__ == "__main__":
    main()
