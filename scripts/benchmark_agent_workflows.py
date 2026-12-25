"""Strict synthetic checks for delegating common JARVIS maintenance tasks.

Only a short fictional task is sent. No workspace access, generated code
execution, model text on disk or retries. Use an idle scoped CLI session.
"""

import argparse
import sys

from benchmark_agents import WORKFLOWS as SUITE
from benchmark_agents import measure, report, summarize
from jarvis_agents import MAX_TASK_SECONDS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode", choices=["solo", "delegate", "lead", "parallel", "review"], required=True
    )
    parser.add_argument("--worker")
    parser.add_argument("--lead-style", choices=("auto", "fast", "thorough"))
    parser.add_argument(
        "--deadline", type=int, help="Server budget per job, 10–14400 seconds. Default 900."
    )
    args = parser.parse_args()
    if args.lead_style and args.mode != "lead":
        parser.error("Use --lead-style with --mode lead.")
    if args.deadline is not None and not 10 <= args.deadline <= MAX_TASK_SECONDS:
        parser.error("Choose a deadline of 10–14400 seconds.")
    if (args.mode == "solo") != (args.worker is None):
        parser.error("Select a worker for exactly the modes that use a remote device.")
    rows = []
    for task in SUITE:
        row = measure(
            task,
            args.mode,
            args.worker,
            (900 if args.deadline is None else args.deadline) + 30,
            deadline=args.deadline,
            lead_style=args.lead_style,
        )
        report(row)
        rows.append(row)
        if row["status"] != "done":
            break
    report(summarize(args.mode, rows, len(SUITE)))
    return int(len(rows) != len(SUITE) or any(r["status"] != "done" for r in rows))


if __name__ == "__main__":
    sys.exit(main())
