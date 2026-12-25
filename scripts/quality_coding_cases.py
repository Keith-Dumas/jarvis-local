"""Synthetic software tasks. Only a candidate and inputs enter the offline sandbox."""

import hashlib
import json
import re
import tempfile
from pathlib import Path

from jarvis.sandbox import CommandSandbox
from jarvis.workspace import Workspace

_SYSTEM = (
    "Write a concise Python 3 function f(x). Return only Python source, with any "
    "necessary standard-library imports. No tests, prints, prose, tools, or file access. "
    "Return JSON-compatible values. Each call is independent."
)

# Each row pairs a single argument with its independently specified result.
# No reference implementation or expected values are included in the request.
_TASKS = {
    "deps": (
        600,
        "x = [dependencies, targets]. The dictionary maps package names to lists of "
        "required package names. Install only the targets and their transitive requirements. "
        "In each wave install every needed package whose prerequisites were all installed "
        "in earlier waves, in sorted name order. Return the list of waves. Install a package "
        "only once. Return None for any needed missing package or reachable dependency cycle. "
        "Unrelated problems must not affect the result.",
        [
            ([{}, []], []),
            ([{"a": [], "junk": ["unknown"]}, ["a", "a"]], [["a"]]),
            ([{"a": ["b"], "b": ["c"]}, ["a"]], None),
            ([{}, ["unknown"]], None),
            ([{"a": ["a"]}, ["a"]], None),
            ([{"a": ["b", "c"], "b": [], "c": ["d"], "d": ["c"]}, ["a"]], None),
            (
                [
                    {"z": ["x", "b", "x"], "b": ["a"], "x": ["a"], "a": [], "q": ["q"]},
                    ["z", "x"],
                ],
                [["a"], ["b", "x"], ["z"]],
            ),
            (
                [{"a": ["c"], "c": [], "b": ["y"], "y": ["z"], "z": []}, ["a", "b"]],
                [["c", "z"], ["a", "y"], ["b"]],
            ),
        ],
    ),
    "cache": (
        620,
        "x = [capacity, events]. Simulate an initially empty least-recently-used cache. "
        "Process events in the given order, with nondecreasing integer times. "
        "[time, key, value, ttl] inserts or replaces, expiring at time + ttl (exclusive). "
        "A zero ttl removes that key without evicting anything else. "
        "[time, key] reads. Return a list of read results, None on a miss. "
        "A write or successful read makes the key most recent. Reads never extend expiry. "
        "Drop expired entries before eviction. Capacity and ttl are nonnegative integers.",
        [
            ([0, [[1, "a", 1, 2], [1, "a"]]], [None]),
            ([2, []], []),
            ([1, [[0, "a", 0, 2], [1, "a"], [2, "a"]]], [0, None]),
            (
                [
                    2,
                    [
                        [1, "a", 1, 8],
                        [1, "b", 2, 8],
                        [1, "a"],
                        [1, "c", 3, 8],
                        [1, "b"],
                        [1, "c"],
                        [1, "a"],
                    ],
                ],
                [1, None, 3, 1],
            ),
            (
                [2, [[0, "a", 4, 7], [0, "b", 8, 1], [1, "c", 9, 2], [1, "a"], [1, "b"]]],
                [4, None],
            ),
            (
                [
                    2,
                    [
                        [0, "a", 7, 2],
                        [0, "b", 3, 7],
                        [1, "a", 6, 5],
                        [1, "c", 4, 9],
                        [2, "a"],
                        [2, "b"],
                        [6, "a"],
                    ],
                ],
                [6, None, None],
            ),
            (
                [1, [[0, "a", 5, 7], [2, "b", 6, 0], [2, "a"], [2, "a", 8, 0], [2, "a"]]],
                [5, None],
            ),
        ],
    ),
    "jobs": (
        720,
        "x is an unsorted list of up to 128 jobs [start, end, points, id]. Each job has "
        "integer start < end, signed integer points, and a unique string id. "
        "Choose a nonoverlapping schedule maximizing total points. A job may start at "
        "the instant another ends. Taking no jobs is allowed. Break ties by fewer jobs, "
        "then by lexicographically smallest list of ids in execution order. "
        "Return [total_points, list_of_ids_in_execution_order].",
        [
            ([], [0, []]),
            ([[0, 1, 0, "a"], [1, 2, -1, "b"]], [0, []]),
            (
                [[1, 4, 2, "a"], [0, 5, 6, "x"], [4, 5, 3, "q"], [-2, 1, 5, "j"]],
                [10, ["j", "a", "q"]],
            ),
            ([[0, 2, 1, "x"], [2, 3, 4, "y"], [0, 3, 5, "z"]], [5, ["z"]]),
            ([[1, 4, 6, "z"], [0, 5, 6, "a"]], [6, ["a"]]),
            (
                [[2, 4, 3, "x"], [0, 2, 4, "b"], [0, 3, 6, "a"], [3, 6, 1, "z"]],
                [7, ["a", "z"]],
            ),
            ([[i, i + 2, 1, str(i)] for i in range(63)], [32, [str(i) for i in range(0, 63, 2)]]),
        ],
    ),
    "changes": (
        700,
        "x = [old, new] contains two JSON values with integers but no floats. Return a "
        "list of changes sorted by final path string. Start at path ''. If both values "
        "are objects, compare by key, descending only into shared keys. Form child paths "
        "by appending '/' and the key with '~' escaped as '~0' and '/' as '~1'. "
        "For a removed key emit ['del', path]. For a new key emit ['set', path, new_value]. "
        "Otherwise emit ['set', path, new_value] for unequal values. Treat arrays as atomic, "
        "object member order as irrelevant and booleans as distinct from integers even "
        "inside arrays. Emit whole added or removed subtrees in one operation each.",
        [
            ([{}, {}], []),
            ([False, 0], [["set", "", 0]]),
            ([{"a": 1}, None], [["set", "", None]]),
            ([{"a": None}, {"b": None}], [["del", "/a"], ["set", "/b", None]]),
            ([{"a": [1, {"x": True}]}, {"a": [1, {"x": 1}]}], [["set", "/a", [1, {"x": 1}]]]),
            ([[{"a": 3, "b": 2}], [{"b": 2, "a": 3}]], []),
            (
                [{"a": {"z": 1}, "skip": 1}, {"skip": 1, "b": {"z": 2}}],
                [["del", "/a"], ["set", "/b", {"z": 2}]],
            ),
            (
                [{"x": {"a/b": 1}, "": 4}, {"x": {"a/b": 2, "~1": 0}, "x!": []}],
                [["del", "/"], ["set", "/x!", []], ["set", "/x/a~1b", 2], ["set", "/x/~01", 0]],
            ),
        ],
    ),
    "terms": (
        580,
        "x is a search query string. Split at whitespace outside double quotes. "
        "A backslash escapes exactly the next character anywhere, including whitespace. "
        "Remove escape markers and grouping quotes, concatenate adjacent fragments and "
        "keep explicitly empty quoted terms. Single quotes are ordinary characters. "
        "Return one [excluded, text] pair per term. excluded is a boolean, true only if "
        "the first raw character of that term was a literal minus sign (remove that "
        "one sign, even if nothing remains). Return None for a trailing unmatched "
        "backslash or an unclosed double quote.",
        [
            (" \n\t", []),
            ('dog -"red fox" a"b c"d', [[False, "dog"], [True, "red fox"], [False, "ab cd"]]),
            (r"a\ b -\"yes\" \\", [[False, "a b"], [True, '"yes"'], [False, "\\"]]),
            (r'""-x "-x" \-x --x', [[False, "-x"], [False, "-x"], [False, "-x"], [True, "-x"]]),
            ('""\t- -""', [[False, ""], [True, ""], [True, ""]]),
            (r'"a\qb" ' + "'c d'", [[False, "aqb"], [False, "'c"], [False, "d'"]]),
            ('ok "unfinished', None),
            ("ok end\\", None),
        ],
    ),
    "peak": (
        660,
        "x is an unsorted list of sessions [user, start, end] with string users "
        "and integer times between -10**9 and 10**9, start <= end. A session is active "
        "from start inclusive to end exclusive. Count distinct active users, so a user "
        "with several simultaneous sessions counts once. Return [peak_count, start, end, "
        "total_duration_at_peak], where start and end bound the earliest maximal continuous "
        "span at peak count. Adjacent spans at peak merge even when the active users change. "
        "If no users were active return [0, None, None, 0].",
        [
            ([], [0, None, None, 0]),
            ([["x", 5, 5]], [0, None, None, 0]),
            ([["x", -(10**9), 10**9]], [1, -(10**9), 10**9, 2 * 10**9]),
            ([["a", 4, 8], ["a", 2, 6], ["b", 3, 7]], [2, 3, 7, 4]),
            ([["a", 1, 5], ["a", 1, 5], ["a", 2, 3]], [1, 1, 5, 4]),
            ([["a", 4, 7], ["b", 2, 4], ["c", 7, 9], ["x", 6, 6]], [1, 2, 9, 7]),
            (
                [["z", 5, 8], ["x", -2, 9], ["a", -1, 0], ["b", 0, 1], ["a", 6, 6]],
                [2, -1, 1, 5],
            ),
            ([["a", 1, 6], ["b", 2, 5], ["c", 3, 4]], [3, 3, 4, 1]),
        ],
    ),
}


def cases():
    return build_requests(_TASKS)


def build_requests(tasks):
    """Expose only the prompts and budgets for a set of independent software tasks."""
    return [
        {
            "id": name,
            "messages": [
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": limit,
        }
        for name, (limit, prompt, _) in tasks.items()
    ]


_PROBE = """import json, runpy
f = runpy.run_path('candidate.py')['f']
with open('inputs.json', encoding='utf-8') as stream:
    for x in json.load(stream):
        print(json.dumps(f(x), allow_nan=False))
"""


def grade(case, message):
    return grade_submission(message, _TASKS[case["id"]][2])


def grade_submission(message, fixtures):
    """Return correctness and a fixed code. Never return arbitrary candidate output."""
    if not isinstance(message, dict) or message.get("tool_calls") or message.get("function_call"):
        return False, "message"
    source = message.get("content")
    if not isinstance(source, str) or not source.strip() or len(source) > 16000 or "\0" in source:
        return False, "source"
    fence = re.fullmatch(r"```(?:py(?:thon)?)?[ \t]*\r?\n(.*?)\n```", source.strip(), re.S | re.I)
    if fence:
        source = fence[1]
    inputs, expected = zip(*fixtures, strict=True)
    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-quality-") as tmp:
            root = Path(tmp)
            sandbox = CommandSandbox(Workspace(root))
            if not sandbox.doctor()[0]:
                return False, "sandbox"
            digests = {}
            for name, content in (
                ("candidate.py", source),
                ("inputs.json", json.dumps(inputs)),
                ("probe.py", _PROBE),
            ):
                data = content.encode()
                (root / name).write_bytes(data)
                digests[name] = hashlib.sha256(data).hexdigest()
            result = sandbox.run(
                ["python3", "-I", "-S", "probe.py"],
                timeout=4,
                output_limit=8192,
                expected_files=digests,
            )
    except UnicodeEncodeError:
        return False, "source"
    except OSError:
        return False, "sandbox"
    if result["stopped"]:
        return False, "stopped"
    if result["returncode"]:
        return False, "runtime"
    try:
        got = [json.loads(line) for line in result["output"].splitlines()]
        # JSON equality here distinguishes 0, 0.0 and false, including nested fields.
        if json.dumps(got, sort_keys=True, allow_nan=False) != json.dumps(expected, sort_keys=True):
            return False, "wrong"
    except (ValueError, RecursionError):
        return False, "output"
    return True, "ok"
