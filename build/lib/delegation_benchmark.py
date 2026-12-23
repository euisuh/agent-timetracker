"""Compare matched solo and delegated agent runs from local measurements."""

import argparse
import json
from pathlib import Path
from statistics import median

STRATEGIES = ("solo", "delegated")
FIELDS = {"task", "trial", "strategy", "passed", "elapsed_ms", "tokens"}


def summarize(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("expected a nonempty JSON array of runs")
    pairs = {}
    for number, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or row.keys() != FIELDS
                or not isinstance(row["task"], str) or not row["task"].strip()
                or row["strategy"] not in STRATEGIES or type(row["passed"]) is not bool
                or any(type(row[key]) is not int or row[key] < 0
                       for key in ("trial", "elapsed_ms", "tokens"))):
            raise ValueError(f"invalid run at row {number}")
        pair = pairs.setdefault((row["task"], row["trial"]), {})
        if row["strategy"] in pair:
            raise ValueError(f"duplicate strategy at row {number}")
        pair[row["strategy"]] = row

    if any(pair.keys() != set(STRATEGIES) for pair in pairs.values()):
        raise ValueError("each task and trial must have both strategies")

    results = {"pairs": len(pairs)}
    for strategy in STRATEGIES:
        runs = [pair[strategy] for pair in pairs.values()]
        results[strategy] = {
            "passed": sum(run["passed"] for run in runs),
            "median_elapsed_ms": median(run["elapsed_ms"] for run in runs),
            "median_tokens": median(run["tokens"] for run in runs),
        }
    results["delegated_minus_solo"] = {
        f"median_{key}": median(pair["delegated"][key] - pair["solo"][key] for pair in pairs.values())
        for key in ("elapsed_ms", "tokens")
    }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, help="JSON array of paired run measurements")
    args = parser.parse_args()
    try:
        report = summarize(json.loads(args.runs.read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        parser.exit(2, f"benchmark: {error}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
