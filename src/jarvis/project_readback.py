"""Narrow, exact project-note readback without retrieval or model inference."""

import json
import re
import uuid
from collections import Counter
from dataclasses import dataclass

from .database import utc_now
from .evidence import current_record
from .streaming import Cancelled


@dataclass(frozen=True)
class Topic:
    key: str
    kinds: tuple[str, ...]
    questions: str


TOPICS = (
    Topic(
        "decisions_and_next_steps",
        ("decision", "next_step"),
        r"(?:show|list) (?:my |the )?(?:(?:current|reviewed|saved) )?project decisions and next steps"
        r"|what are (?:my |the )?project decisions and next steps"
        r"|(?:show|list) (?:my |the )?decisions and next steps for this project"
        r"|what are (?:my |the )?decisions and next steps for this project",
    ),
    Topic(
        "decisions",
        ("decision",),
        r"(?:show|list) (?:my |the )?(?:(?:current|reviewed|saved) )?project decisions"
        r"|what are (?:my |the )?project decisions"
        r"|(?:show|list) (?:my |the )?decisions for this project"
        r"|what are (?:my |the )?decisions for this project",
    ),
    Topic(
        "next_steps",
        ("next_step",),
        r"(?:show|list) (?:my |the )?(?:(?:current|reviewed|saved) )?project next steps"
        r"|what are (?:my |the )?project next steps"
        r"|(?:show|list) (?:my |the )?next steps for this project"
        r"|what are (?:my |the )?next steps for this project",
    ),
    Topic(
        "questions",
        ("question",),
        r"(?:show|list) (?:my |the )?(?:(?:current|reviewed|saved|open) )?project questions"
        r"|what are (?:my |the )?(?:open )?project questions"
        r"|(?:show|list) (?:my |the )?(?:open )?questions for this project"
        r"|what are (?:my |the )?(?:open )?questions for this project",
    ),
    Topic(
        "overview",
        ("decision", "next_step", "question"),
        r"(?:show|list) (?:my |the )?(?:current )?reviewed project (?:state|notes|overview)"
        r"|(?:show|list) (?:the )?(?:current )?reviewed (?:state|notes) for this project"
        r"|what is the (?:current )?reviewed state of this project",
    ),
)

KIND_LABELS = {"decision": "decisions", "next_step": "next steps", "question": "questions"}
ITEM_LIMIT = 12
SCAN_LIMIT = 1000  # ProjectService also caps a project at 1,000 saved items.


def topic(query):
    # Advice, commands, historical questions, unsupported compound requests, and
    # quoted instructions deliberately remain normal inference requests.
    clean = " ".join(query.casefold().replace("’", "'").split())
    return next(
        (
            item
            for item in TOPICS
            if re.fullmatch("(?:" + item.questions + r")\s*[?!.]{0,3}", clean)
        ),
        None,
    )


def evidence_current(connection, project_id, item):
    if not item["record_id"]:
        return not item["quote"]
    if not current_record(connection, item["record_id"]) or not item["quote"].strip():
        return False
    return bool(
        connection.execute(
            "SELECT 1 FROM import_records r WHERE r.id=? AND instr(r.content,?)>0"
            " AND EXISTS(SELECT 1 FROM project_members m WHERE m.project_id=? AND m.record_id=r.id)",
            (item["record_id"], item["quote"], project_id),
        ).fetchone()
    )


def snapshot(project, item):
    sourced = bool(item["record_id"])
    text = item["note"] + ("\nSupporting quote: " + item["quote"] if sourced else "")
    return {
        "source_id": "P" + item["id"],
        "title": project["name"] + " · " + item["kind"],
        "path": "project:" + project["id"],
        "start_line": 1,
        "end_line": max(1, len(text.splitlines())),
        "text": text,
        "line_basis": "reviewed project note snapshot",
        "context_kind": "project_item",
        "project_id": project["id"],
        "project_name": project["name"],
        "project_revision": project["revision"],
        "project_status": project["status"],
        "item_id": item["id"],
        "item_revision": item["revision"],
        "item_status": item["status"],
        "item_kind": item["kind"],
        "item_updated_at": item["updated_at"],
        "note": item["note"],
        "note_basis": "sourced_note" if sourced else "user_note",
        "record_id": item["record_id"],
        "quote": item["quote"],
        "evidence_current": True,
    }


def reviewed_state(connection, project, selected, char_budget):
    rows = [
        dict(row)
        for row in connection.execute(
            "SELECT * FROM project_items WHERE project_id=? AND status='open' AND kind IN ("
            + ",".join("?" for _ in selected.kinds)
            + ") ORDER BY updated_at DESC,id LIMIT ?",
            (project["id"], *selected.kinds, SCAN_LIMIT + 1),
        )
    ]
    eligible, needs_review = [], 0
    for item in rows[:SCAN_LIMIT]:
        if evidence_current(connection, project["id"], item):
            eligible.append(item)
        else:
            needs_review += 1
    counts = Counter(item["kind"] for item in eligible)
    included, remaining = [], char_budget
    for item in eligible:
        size = len(json.dumps({k: item[k] for k in ("kind", "note", "quote")}, ensure_ascii=False))
        if len(included) < ITEM_LIMIT and size <= remaining:
            included.append(item)
            remaining -= size
    coverage = {
        "limit": ITEM_LIMIT,
        "char_budget": char_budget,
        "selected": len(included),
        "eligible_open_items": len(eligible),
        "has_more": len(included) < len(eligible) or len(rows) > SCAN_LIMIT,
        "needs_review": needs_review,
        "missing_categories": [kind for kind in selected.kinds if not counts[kind]],
        "scan_limit": SCAN_LIMIT,
        "scan_limited": len(rows) > SCAN_LIMIT,
    }
    sources = [snapshot(project, item) for item in included]
    lines = [
        f"Reviewed open notes for project {json.dumps(project['name'], ensure_ascii=False)}"
        f" ({project['status']}; project revision {project['revision']}):",
        "These are saved notes, not proof that work was performed.",
    ]
    for kind in selected.kinds:
        lines.append(KIND_LABELS[kind].capitalize() + ":")
        chosen = [item for item in included if item["kind"] == kind]
        if not counts[kind]:
            lines.append(f"No current reviewed open {KIND_LABELS[kind]} are available.")
        elif not chosen:
            lines.append("No notes from this category fit within this bounded selection.")
        for item in chosen:
            basis = "Sourced note" if item["record_id"] else "User note (no supporting record)"
            value = json.dumps(item["note"], ensure_ascii=False)
            line = f"- {basis} · open · revision {item['revision']}: {value} [P{item['id']}]"
            if item["record_id"]:
                line += "\n  Saved supporting quote: " + json.dumps(
                    item["quote"], ensure_ascii=False
                )
            lines.append(line)
    if needs_review:
        lines.append(
            f"Excluded {needs_review} open sourced note(s) whose evidence is missing, changed, "
            "withdrawn, inactive, or no longer in scope. Review them in Projects."
        )
    if coverage["has_more"]:
        lines.append(
            f"Showing {len(included)} of {len(eligible)} eligible current open notes checked "
            f"(at most {ITEM_LIMIT}; {char_budget:,}-character saved-note budget). "
            "Open Projects for the complete reviewed list."
        )
    if coverage["scan_limited"]:
        lines.append(f"Only the {SCAN_LIMIT:,} most recent open notes were checked.")
    return "\n".join(lines), sources, coverage


def start_readback(database, conversation_id, query, selected, cancel, requested, context_chars):
    # Scope, revisions, eligibility, and immutable evidence are read and published
    # in one transaction. Later edits do not alter the saved result of this turn.
    with database.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if cancel.is_set():
            raise Cancelled("Turn cancelled")
        row = connection.execute(
            "SELECT p.* FROM projects p JOIN conversation_projects cp ON cp.project_id=p.id "
            "WHERE cp.conversation_id=?",
            (conversation_id,),
        ).fetchone()
        if row is None:
            raise ValueError("This readback needs a project-scoped conversation")
        project = dict(row)
        answer, sources, coverage = reviewed_state(
            connection, project, selected, min(2000, context_chars // 9)
        )
        route = {
            "model": None,
            "requested": requested,
            "reason": "Read directly from current reviewed project notes; no model inference.",
            "response_mode": "reviewed_project",
            "task": "project",
            "fallback": False,
            "project_id": project["id"],
            "readback_kind": selected.key,
            "selection": coverage,
        }
        turn_id, now = uuid.uuid4().hex, utc_now()
        if cancel.is_set():
            raise Cancelled("Turn cancelled")
        connection.execute(
            "INSERT INTO turns(id,conversation_id,status,route,sources,created_at) VALUES (?,?,'running',?,?,?)",
            (turn_id, conversation_id, json.dumps(route), json.dumps(sources), now),
        )
        connection.execute(
            "INSERT INTO messages(conversation_id,role,content,created_at,turn_id) VALUES (?,'user',?,?,?)",
            (conversation_id, query, now, turn_id),
        )
        connection.execute(
            "UPDATE conversations SET updated_at=? WHERE id=?", (now, conversation_id)
        )
    return turn_id, route, sources, answer
