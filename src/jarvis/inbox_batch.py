"""Persist a reviewed inbox move plan and recover its individual journaled moves."""

import errno
import fcntl
import json
import tarfile
import zipfile
from collections import Counter
from contextlib import contextmanager

from .database import utc_now
from .inbox_organizer import InboxBusy, integer

PLAN = "inbox-plan"
ITEM = "inbox-plan-item"


class InboxBatch:
    def __init__(self, organizer):
        self.organizer = organizer
        self.db = organizer.db
        self.root = str(organizer.root)

    @contextmanager
    def exclusive(self):
        with (self.organizer.service.root / "sort-plan.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise InboxBusy("Another inbox sort operation is running") from exc
            yield

    def _insert(self, action, detail):
        with self.db.connect() as c:
            return c.execute(
                "INSERT INTO import_events(action,detail,created_at) VALUES (?,?,?)",
                (action, json.dumps(detail), utc_now()),
            ).lastrowid

    @staticmethod
    def _read(row):
        return {**json.loads(row["detail"]), "id": row["id"]}

    def _save(self, action, record):
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_events SET detail=? WHERE id=? AND action=?",
                (json.dumps(record), record["id"], action),
            )

    def _get(self, id, action):
        with self.db.connect() as c:
            row = c.execute(
                """SELECT id, detail FROM import_events
                   WHERE id=? AND action=? AND json_extract(detail,'$.root')=?""",
                (integer(id, 1, 2**63 - 1), action, self.root),
            ).fetchone()
        if row is None:
            raise ValueError("Unknown inbox sort plan or item")
        return self._read(row)

    def create(self):
        return self._insert(PLAN, {"root": self.root, "state": "building", "created_at": utc_now()})

    def recent(self):
        with self.db.connect() as c:
            rows = c.execute(
                """SELECT id, detail FROM import_events
                   WHERE action=? AND json_extract(detail,'$.root')=?
                   ORDER BY id DESC LIMIT 20""",
                (PLAN, self.root),
            ).fetchall()
        return [self._read(row) for row in rows]

    def page(self, id, limit=30, offset=0):
        plan = self._get(id, PLAN)
        values = (
            ITEM,
            id,
            integer(limit, 1, 100) + 1,
            integer(offset, 0, 1_000_000),
        )
        with self.db.connect() as c:
            rows = c.execute(
                """SELECT id, detail FROM import_events WHERE id > ?2 AND action=?1
                   AND json_extract(detail,'$.plan_id')=?2 ORDER BY id LIMIT ?3 OFFSET ?4""",
                values,
            ).fetchall()
            totals = c.execute(
                """SELECT json_extract(detail,'$.status') AS status, count(*) AS entries,
                          sum(json_extract(detail,'$.selected')) AS selected
                   FROM import_events WHERE id > ?2 AND action=?1
                   AND json_extract(detail,'$.plan_id')=?2 GROUP BY status""",
                (ITEM, id),
            ).fetchall()
        return {
            **plan,
            "counts": {row["status"]: row["entries"] for row in totals},
            "selected": sum(row["selected"] or 0 for row in totals),
            "items": [self._read(row) for row in rows[:limit]],
            "offset": offset,
            "has_more": len(rows) > limit,
        }

    def _state(self, plan, state, reason=None):
        plan.update(state=state, reason=reason, updated_at=utc_now())
        self._save(PLAN, plan)

    def _classify(self, path, size):
        item = {"path": path, "size": size, "selected": False}
        try:
            info = self.organizer.preview(path, reuse_receipt=True)
        except (zipfile.BadZipFile, tarfile.TarError, EOFError, ValueError, OSError) as exc:
            status = "blocked"
            if size > self.organizer.service.settings.import_max_mb * 1024**2:
                status = "oversize"
            elif isinstance(exc, FileNotFoundError):
                status = "changed"
            elif isinstance(exc, NotADirectoryError):
                status = "conflict"
            return {**item, "status": status, "reason": str(exc)[:500]}
        item.update(
            destination=info["destination"],
            sha256=info["sha256"],
            category=info["category"],
            duplicate=info["duplicate"],
            in_manifest=info["in_manifest"],
        )
        if path == info["destination"]:
            item["status"] = "in-place"
        elif not info["archive_scan_complete"] and not info["archive_validated"]:
            item["status"] = "inspection-incomplete"
            item["reason"] = "Validate the archive through ingestion before moving it."
        elif not info["destination_available"]:
            item["status"] = "conflict"
            item["reason"] = "The destination is occupied or unavailable."
        elif info["category"] == "other":
            item["status"] = "unclassified"
            item["reason"] = "Inspect this file individually before choosing where it belongs."
        else:
            item.update(status="ready", selected=True)
        return item

    def build(self, id):
        plan = self._get(id, PLAN)
        if plan["state"] != "building":
            raise ValueError("Only an interrupted preview can be rebuilt")
        # An interrupted scan may be restarted. Its rows have never been approved for moves.
        with self.db.connect() as c:
            c.execute(
                """DELETE FROM import_events WHERE action=?
                   AND json_extract(detail,'$.plan_id')=?""",
                (ITEM, id),
            )
        destinations = {}
        hashes = Counter()
        items = self.organizer.service.eligible_paths()
        for path, info in items:
            if self.organizer.service.cancel.is_set():
                raise InterruptedError("The preview was interrupted")
            name = str(path.relative_to(self.organizer.root))
            record = {"root": self.root, "plan_id": id, **self._classify(name, info.st_size)}
            digest = record.get("sha256")
            if digest:
                hashes[digest] += 1
                record["duplicate_in_plan"] = hashes[digest] > 1
            if record["status"] == "ready":
                destination = record["destination"]
                if destination in destinations:
                    record.update(
                        status="conflict",
                        selected=False,
                        reason="Multiple inbox files propose the same destination.",
                    )
                    first_id = destinations[destination]
                    if first_id:
                        first = self._get(first_id, ITEM)
                        first.update(status="conflict", selected=False, reason=record["reason"])
                        self._save(ITEM, first)
                        destinations[destination] = None
                else:
                    destinations[destination] = self._insert(ITEM, record)
                    continue
            self._insert(ITEM, record)
        self._state(plan, "ready")

    def select(self, id, selected):
        if type(selected) is not bool:
            raise ValueError("selected must be true or false")
        with self.exclusive():
            item = self._get(id, ITEM)
            if self._get(item["plan_id"], PLAN)["state"] != "ready" or item["status"] != "ready":
                raise ValueError("This move is unavailable for selection")
            item["selected"] = selected
            self._save(ITEM, item)
        return item

    def _work_items(self, id, *statuses):
        cursor = id
        marks = ",".join("?" for _ in statuses)
        while True:
            with self.db.connect() as c:
                rows = c.execute(
                    f"""SELECT id, detail FROM import_events WHERE id>? AND action=?
                        AND json_extract(detail,'$.plan_id')=? AND json_extract(detail,'$.selected')
                        AND json_extract(detail,'$.status') IN ({marks}) ORDER BY id LIMIT 100""",
                    (cursor, ITEM, id, *statuses),
                ).fetchall()
            if not rows:
                break
            cursor = rows[-1]["id"]
            yield from (self._read(row) for row in rows)

    def apply(self, id):
        plan = self._get(id, PLAN)
        if plan["state"] not in {"ready", "applying"}:
            raise ValueError("This sort plan is unavailable for applying")
        self._state(plan, "applying")
        for item in self._work_items(id, "ready", "applying"):
            if self.organizer.service.cancel.is_set():
                raise InterruptedError("Moving was interrupted")
            item.update(status="applying", reason=None)
            self._save(ITEM, item)
            try:
                move = self.organizer.move(
                    item["path"],
                    item["sha256"],
                    expected_destination=item["destination"],
                    batch_id=id,
                )
            except (InboxBusy, InterruptedError):
                raise
            except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile, EOFError) as exc:
                item.update(status="move-blocked", reason=self._reason(exc))
            else:
                item.update(status="moved", move_id=move["id"])
            self._save(ITEM, item)
        self._state(plan, "applied")

    def undo(self, id):
        plan = self._get(id, PLAN)
        if plan["state"] not in {"applying", "applied", "undoing"}:
            raise ValueError("This sort plan is unavailable for undo")
        self._state(plan, "undoing")
        blocked = False
        for item in self._work_items(id, "moved", "applying", "move-blocked", "undo-blocked"):
            if self.organizer.service.cancel.is_set():
                raise InterruptedError("Undo was interrupted")
            try:
                move_id = item.get("move_id")
                if not move_id:
                    previous = self.organizer._previous_move(item["path"], item["sha256"], id)
                    move_id = previous["id"] if previous else None
                if move_id is None:
                    continue
                self.organizer.undo(move_id)
            except (InboxBusy, InterruptedError):
                raise
            except (OSError, ValueError) as exc:
                item.update(status="undo-blocked", reason=self._reason(exc))
                blocked = True
            else:
                item.update(status="undone", reason=None)
            self._save(ITEM, item)
        self._state(plan, "undoing" if blocked else "undone")

    @staticmethod
    def _reason(exc):
        if getattr(exc, "errno", None) == errno.ENOENT:
            return "A reviewed path is no longer available."
        return str(exc)[:500]
