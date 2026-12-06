"""Summarize raw JSONL samples without including warm-up attempts."""

import json
import math
import sys
from collections import defaultdict
from pathlib import Path

LIMIT_MS = 2000


def p95(samples):
    return sorted(samples)[math.ceil(0.95 * len(samples)) - 1] if samples else None


def show(value):
    return f"{value:.1f}" if value is not None and math.isfinite(value) else "—"


def summarize_ui(rows):
    def duration(row):
        return row.get("elapsed", math.inf)

    values = [duration(row) for row in rows]
    successful = [value for value in values if math.isfinite(value)]
    within = sum(value <= LIMIT_MS for value in values)
    return [
        len(rows),
        len(rows) - len(successful),
        show(p95(values)),
        show(max(successful, default=None)),
        f"{within}/{len(rows)}",
        len(rows) - within,
    ]


def deltas(rows, field):
    return [row[field] - row["started"] for row in rows if row.get(field) is not None]


def summarize_cancel(rows):
    late = rows[0]["phase"] == "late"
    worker = deltas(rows, "workerAt")
    missing = len(rows) - len(worker)
    over = sum(value > LIMIT_MS for value in worker) + (0 if late else missing)
    errors = sum(
        bool(row.get("error"))
        or row.get("status") != (409 if late else 202)
        or row.get("terminal") != ("COMPLETED" if late else "CANCELLED")
        for row in rows
    )
    locks = [
        row["lockReturnAt"] - row["lockAt"]
        for row in rows
        if row.get("lockReturnAt") is not None and row.get("lockAt") is not None
    ]
    return [
        len(rows),
        errors,
        missing,
        show(p95(worker)),
        show(max(worker, default=None)),
        over,
        show(p95(deltas(rows, "flagAt"))),
        show(p95(deltas(rows, "httpAt"))),
        show(p95(deltas(rows, "terminalAt"))) if not late else "—",
        show(max(locks, default=None)),
    ]


def main():
    groups = defaultdict(list)
    for path in sys.argv[1:]:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["suite"] in {"ui", "cancel"} and not row["warmup"]:
                groups[row["suite"], row.get("operation") or row["phase"]].append(row)

    sections = [
        row
        for (suite, name), rows in groups.items()
        if suite == "ui" and name.startswith("section:")
        for row in rows
    ]
    if sections:
        groups["ui", "Все переходы"] = sections
    cancellations = [
        row
        for (suite, name), rows in groups.items()
        if suite == "cancel" and name != "late"
        for row in rows
    ]
    if cancellations:
        groups["cancel", "Все команды до коммита"] = cancellations

    cancel_columns = (
        "Попытки | Ошибки | Без действия | p95 Worker | Макс. Worker | За порогом | "
        "p95 Redis | p95 HTTP | p95 коммит | Макс. SQL-блокировка"
    )
    for suite, columns, summary in (
        (
            "ui",
            "Попытки | Ошибки | p95 | Максимум | ≤2000 мс | За порогом",
            summarize_ui,
        ),
        ("cancel", cancel_columns, summarize_cancel),
    ):
        print(f"| {suite} | {columns} |")
        print("|" + "---|" * (len(columns.split("|")) + 1))
        for (row_suite, operation), rows in groups.items():
            if row_suite == suite:
                print("| " + " | ".join(map(str, [operation, *summary(rows)])) + " |")
        print()


if __name__ == "__main__":
    main()
