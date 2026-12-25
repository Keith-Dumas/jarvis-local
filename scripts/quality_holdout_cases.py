"""Unseen JARVIS software checks for a final comparison after model selection."""

if __package__:
    from .quality_coding_cases import build_requests, grade_submission
else:
    from quality_coding_cases import build_requests, grade_submission


_TASKS = {
    "stream": (
        500,
        "x is a list of arbitrary text chunks from a chat event stream. Reassemble "
        "lines across chunks. CRLF, CR and LF each count as one line ending. "
        "In each event keep only lines equal to 'data' (empty value) or beginning "
        "with 'data:' (remove that prefix and at most one following ASCII space). "
        "A terminated blank line flushes the event. Join its data values with a "
        "single LF between them. Return the list of flushed payload strings. "
        "Ignore events with no data lines and unfinished events at EOF. Stop just "
        "before the first flushed payload exactly equal to '[DONE]'.",
        [
            ([], []),
            (["data: tail\n"], []),
            (["data: one\r", "\n", "da", "ta:two\r", "\n\r", "\n"], ["one\ntwo"]),
            (["data:x\r\rdata: y\n\ndata: z\r\n\r\n"], ["x", "y", "z"]),
            (["\n: hi\nevent: delta\n\nData: skip\n\ndata\ndata:\n\ndata:\n\n"], ["\n", ""]),
            (["data:  a:b \ndata:\tword\n\n   \n\n"], [" a:b \n\tword"]),
            (["data: 1\n\ndata: [DO", "NE]\n\ndata: not sent\n\n"], ["1"]),
            (["data:[DONE]\ndata:more\n\ndata:x\n\n"], ["[DONE]\nmore", "x"]),
        ],
    ),
    "revisions": (
        440,
        "x is an unordered list of exported messages [account, thread, id, revision, "
        "sent_at, text]. The first three strings together identify one message. "
        "Keep the row with highest integer revision per message. Break revision ties "
        "by later input position. A winning text of None means deletion. Empty text "
        "is valid. Return all surviving [account, thread, id, text] rows sorted by "
        "the winner's integer sent_at ascending, then account, thread and id as "
        "case-sensitive strings. Do not merge identities across accounts or threads.",
        [
            ([], []),
            ([["a", "t", "1", 0, 0, None]], []),
            (
                [["a", "t", "1", 2, 0, None], ["a", "t", "1", 1, 1, "stale"]],
                [],
            ),
            (
                [["a", "t", "1", 7, 3, "yes"], ["a", "t", "1", 7, 2, None]],
                [],
            ),
            (
                [["b", "s", "2", 1, 0, None], ["b", "s", "2", 1, 0, ""]],
                [["b", "s", "2", ""]],
            ),
            (
                [
                    ["a", "t", "x", 4, 9, "old"],
                    ["a", "t", "y", 2, 6, "other"],
                    ["a", "t", "x", 5, 1, "new"],
                    ["a", "t", "x", 3, 7, "stale"],
                ],
                [["a", "t", "x", "new"], ["a", "t", "y", "other"]],
            ),
            (
                [
                    ["a", "t", "2", 3, 1, "p"],
                    ["A", "t", "2", 0, 1, "q"],
                    ["a", "s", "2", 3, 1, "r"],
                    ["a", "t", "10", 4, 1, "s"],
                    ["z", "p", "3", 5, -3, "first"],
                ],
                [
                    ["z", "p", "3", "first"],
                    ["A", "t", "2", "q"],
                    ["a", "s", "2", "r"],
                    ["a", "t", "10", "s"],
                    ["a", "t", "2", "p"],
                ],
            ),
        ],
    ),
    "edits": (
        580,
        "x = [text, edits]. Apply unsorted [start, end, replacement_string] edits "
        "simultaneously using half-open UTF-8 BYTE offsets in the original text. "
        "Return the edited string or None on invalid input. Integer offsets must "
        "be in bounds at character boundaries with start <= end. Nonempty ranges "
        "may touch but not overlap. Insertions (start == end) are invalid strictly "
        "inside a replaced range. At the same offset, apply all insertions in input "
        "order before any replacement starting there.",
        [
            (["unchanged", []], "unchanged"),
            (["", [[0, 0, "hi"]]], "hi"),
            (["abcdef", [[4, 6, "!"], [0, 1, "long"], [1, 3, ""]]], "longd!"),
            (["aé🍋b", [[3, 7, "X"], [1, 3, "ü"], [8, 8, "!"]]], "aüXb!"),
            (["🍋", [[2, 2, "X"]]], None),
            (["é", [[0, 1, ""]]], None),
            (["abcd", [[0, 2, "L"], [2, 4, "R"], [2, 2, "a"], [2, 2, "b"]]], "LabR"),
            (["abcd", [[1, 1, "X"], [0, 3, "Y"]]], None),
            (["abcd", [[0, 3, "L"], [2, 4, "R"]]], None),
            (["abcd", [[1, 2, "a"], [1, 2, "b"]]], None),
            (["a", [[-1, 0, "bad"]]], None),
            (["a", [[0, 2, "bad"]]], None),
            (["a", [[1, 0, "bad"]]], None),
        ],
    ),
    "packing": (
        600,
        "x = [budget, chunks]. Each retrieved chunk is [source_name, token_cost, score]. "
        "Select at most one chunk per source name and stay within the total token "
        "budget. Maximize total score, then minimize tokens used, then choose the "
        "lexicographically smallest ascending list of original zero-based indices. "
        "Return that index list. Empty selection is allowed. Budget is 0 to 300, "
        "costs are positive integers, scores are signed integers, up to 60 chunks.",
        [
            ([10, []], []),
            ([0, [["a", 1, 5]]], []),
            ([20, [["a", 1, -1], ["b", 2, 0]]], []),
            ([10, [["a", 6, 10], ["b", 5, 8], ["c", 5, 8]]], [1, 2]),
            ([8, [["a", 4, 6], ["b", 4, 1], ["a", 4, 7]]], [1, 2]),
            ([5, [["a", 5, 9], ["a", 2, 4], ["b", 3, 6]]], [1, 2]),
            ([5, [["a", 5, 9], ["b", 3, 9], ["c", 4, 9]]], [1]),
            ([5, [["z", 2, 4], ["a", 5, 9], ["m", 3, 5]]], [0, 2]),
            ([4, [["a", 3, 2], ["b", 2, 4], ["a", 2, 4], ["c", 2, 4]]], [1, 2]),
            ([30, [[str(i), 2, 1] for i in range(40)]], list(range(15))),
        ],
    ),
}


def cases():
    return build_requests(_TASKS)


def grade(case, message):
    return grade_submission(message, _TASKS[case["id"]][2])
