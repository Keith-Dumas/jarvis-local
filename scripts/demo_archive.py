"""Import and search a fictional Instagram ZIP offline in a disposable JARVIS library."""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile


def offline(event, args):
    if event.startswith("socket."):
        raise RuntimeError("Network access is disabled in the archive demo")


def demo():
    sys.addaudithook(offline)
    from jarvis.config import Settings
    from jarvis.database import Database
    from jarvis.import_service import ImportService
    from jarvis.knowledge import lexical, neighbors

    settings = Settings.from_env()
    settings.initialize()
    db = Database(settings.database)
    imports = ImportService(settings, db)
    archive = settings.inbox / "instagram-demo.zip"
    member = "your_instagram_activity/messages/inbox/river_01/message_1.json"
    question = "Where should we meet for the hike?"
    answer = "Meet at Fernlight Bridge at nine."
    thread = {
        "title": "Saturday hike",
        "thread_path": "inbox/river_01",
        "participants": [{"name": "Juniper"}, {"name": "River"}],
        "messages": [
            {"sender_name": "Juniper", "timestamp_ms": 1700000060000, "content": answer},
            {"sender_name": "River", "timestamp_ms": 1700000000000, "content": question},
        ],
    }
    with ZipFile(archive, "x") as export:
        export.writestr(member, json.dumps(thread))

    (first,) = imports.scan()
    before = imports.store.summary()
    if first["status"] != "complete" or before["records"] != 2:
        raise RuntimeError("Expected two indexed messages from the sample ZIP")
    print("Imported 2 fictional Instagram messages into a temporary library.")

    # A new path forces a content hash check instead of reusing the scan receipt.
    archive.rename(settings.inbox / "renamed.zip")
    (second,) = imports.scan()
    if (
        not second.get("duplicate")
        or second["id"] != first["id"]
        or imports.store.summary() != before
    ):
        raise RuntimeError("The renamed ZIP was not recognized as a duplicate")
    print("Rescanned the renamed ZIP. Same SHA-256, still 1 import and 2 messages.")

    (hit,) = lexical(db, "Fernlight", inbox=settings.inbox)
    reply = imports.store.record(hit["record_id"])
    (previous,) = neighbors(db, reply["id"])
    (source,) = reply["origins"]
    if (
        reply["platform"] != "instagram"
        or (reply["author"], reply["content"]) != ("Juniper", answer)
        or (previous["author"], previous["content"]) != ("River", question)
        or previous["occurred_at"] >= reply["occurred_at"]
        or (source["member"], source["locator"]) != (member, "messages[0]")
    ):
        raise RuntimeError("The search result did not match the original message and context")
    print('Search for "Fernlight" found 1 reply in its conversation.')
    for row in (previous, reply):
        print(f"  {row['author']} — {row['content']}")
    print(f"Source: {source['filename']} / {source['member']} / {source['locator']}")


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="No account, model, network or personal files required. Cleans up on exit.",
    )
    parser.parse_args()
    # Start Python with fresh settings before any JARVIS modules can read defaults.
    with tempfile.TemporaryDirectory(prefix="jarvis-demo-") as temp:
        root = Path(temp).resolve()
        child = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                "import runpy, sys; runpy.run_path(sys.argv[1])['demo']()",
                str(Path(__file__).resolve()),
            ],
            cwd=root,
            env={
                "HOME": str(root),
                "TMPDIR": str(root),
                "JARVIS_HOME": str(root / "library"),
                "JARVIS_IMPORT_INBOX": str(root / "inbox"),
                "JARVIS_WORKSPACE": str(root / "workspace"),
                "JARVIS_IMPORT_WATCH": "0",
            },
        )
    if child.returncode:
        raise SystemExit(child.returncode)
    print("Temporary library removed.")


if __name__ == "__main__":
    main()
