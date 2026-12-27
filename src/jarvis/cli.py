from __future__ import annotations

import argparse
import fcntl
import json
import select
import sqlite3
import sys
import webbrowser
from pathlib import Path
from typing import Any

from . import __version__, qwen4
from .agent import JarvisAgent
from .config import Settings
from .database import Database
from .ingestion import Ingester
from .model_controls import read_policy, read_token_budget
from .ollama import OllamaClient, OllamaError
from .retrieval import Retriever
from .routing import MODELS, QWEN_POLICIES, ModelRouter, available_memory_gib, installed_name
from .sandbox import CommandSandbox
from .streaming import StreamError
from .warm_runner import release_idle
from .workspace import Workspace


def approval_prompt(name: str, arguments: dict[str, Any], timeout: int = 120) -> bool:
    print(f"\nApproval required for tool: {name}")
    print(json.dumps(arguments, indent=2, ensure_ascii=False))
    if not sys.stdin.isatty():
        print("Denied: approval requires an interactive terminal.")
        return False
    print(f"Allow this one action? [y/N] (expires in {timeout} seconds) ", end="", flush=True)
    if not select.select([sys.stdin], [], [], timeout)[0]:
        print("Approval expired.")
        return False
    answer = sys.stdin.readline().strip().lower()
    return answer in {"y", "yes"}


def tool_notice(name: str, arguments: dict[str, Any]) -> None:
    detail = json.dumps(arguments, ensure_ascii=False)
    print(f"[tool] {name} {detail[:300]}")


def is_exit_command(value: str) -> bool:
    return value.strip().lower() in {"q", "quit", "exit", "/q", "/quit", "/exit"}


def create_components(settings: Settings):
    settings.initialize()
    database = Database(settings.database)
    ollama = OllamaClient(settings.ollama_url)
    retriever = Retriever(database, ollama, settings.embed_model)
    return database, ollama, retriever


def command_init(settings: Settings, _args: argparse.Namespace) -> int:
    settings.initialize()
    Database(settings.database)
    print("JARVIS initialized.")
    print(f"Data:      {settings.home}")
    print(f"Workspace: {settings.workspace}")
    print(f"Database:  {settings.database}")
    return 0


def command_doctor(settings: Settings, _args: argparse.Namespace) -> int:
    settings.initialize()
    database = Database(settings.database)
    policy = read_policy(database)
    pinned = QWEN_POLICIES.get(policy) if settings.auto_route else settings.chat_model
    native = qwen4.canonical_model(pinned)
    budget = read_token_budget(
        database, settings.context_tokens, settings.response_tokens, native=bool(native)
    )
    print(f"JARVIS {__version__}")
    print(f"Workspace: {settings.workspace} [ok]")
    print(f"Database:  {settings.database} [ok]")
    client = OllamaClient(settings.ollama_url, timeout=10)
    try:
        models = client.models()
    except OllamaError:
        print("Ollama:    unavailable")
        if not native:
            return 1
        # Native chat is independent of the Ollama service used by embeddings.
        models = qwen4.installed_models()
        print(f"Model: {settings.embed_model} [unknown, Ollama unavailable]")
        offline = True
    else:
        print(f"Ollama:    {settings.ollama_url} [ok]")
        offline = False

    memory = available_memory_gib()
    missing = offline
    if pinned:
        required = [native or pinned]
    elif policy == "classic":
        required = [*MODELS, settings.chat_model]
    else:
        # Adaptive and fixed tiers can use their base or a smaller installed model.
        try:
            route = ModelRouter().choose(
                "", models, settings.chat_model, policy=policy, memory_gib=memory
            )
            required = [route.model]
        except ValueError as exc:
            print(f"Chat unavailable: {exc}")
            required = []
            missing = True
    if not offline:
        required.append(settings.embed_model)
    for model in dict.fromkeys(required):
        installed = installed_name(model, models) is not None
        print(f"Model: {model} [{'ok' if installed else 'missing'}]")
        if not installed:
            missing = True
            if qwen4.canonical_model(model):
                print("  Check the local Qwen 4 GGUF checkpoint and llama.cpp runner in Models.")
            else:
                print(f"  Install with: ollama pull {model}")
    available, detail = CommandSandbox(Workspace(settings.workspace)).doctor()
    print(
        f"Command sandbox: {'ok' if available else 'unavailable — commands disabled'} ({detail.strip()})"
    )
    print(f"Available RAM: {memory:.1f} GiB")
    print(
        f"Configured context: {budget['context_tokens']} tokens, "
        f"maximum reply: {budget['response_tokens']} tokens"
    )
    print(f"Tool policy: {settings.tool_policy}; automatic routing: {settings.auto_route}")
    return 1 if missing else 0


def command_ingest(settings: Settings, args: argparse.Namespace) -> int:
    database, ollama, _retriever = create_components(settings)
    ingester = Ingester(database, ollama, settings.embed_model)
    results = ingester.ingest(Path(args.path), force=args.force)
    if not results:
        print("No supported documents found.")
        return 0
    for item in results:
        mode = "vectors+text" if item.embedded else "text index"
        print(f"{item.status:9} {item.path} ({item.chunks} chunks, {mode})")
    return int(any(item.status.startswith("error:") for item in results))


def command_import(settings, args):
    from .import_service import ImportService, InboxWatcher

    settings.initialize()
    service = ImportService(settings, Database(settings.database))
    action = getattr(args, "action", "file")
    if action == "file":
        result = service.import_path(Path(args.path), retry=args.retry)
    elif action == "embed":
        result = service.embed(OllamaClient(settings.ollama_url))
    elif action == "scan":
        result = service.scan()
    elif action == "coverage":
        from .archive_coverage import inventory
        from .inbox_organizer import InboxOrganizer

        result = inventory(InboxOrganizer(service))
    elif action == "watch":
        watcher = InboxWatcher(service)
        print(f"Watching {settings.inbox}. Ctrl+C to stop.", flush=True)
        try:
            watcher.run()
        except KeyboardInterrupt:
            watcher.stop.set()
        return 0
    else:
        result = {
            "inbox": str(settings.inbox),
            "summary": service.store.summary(),
            "imports": service.store.batches(),
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if isinstance(result, dict) and result.get("status") == "error":
        return 1
    if isinstance(result, list) and any(r.get("status") == "error" for r in result):
        return 1
    return 0


def command_search(settings: Settings, args: argparse.Namespace) -> int:
    _database, _ollama, retriever = create_components(settings)
    filters = {
        key: getattr(args, key)
        for key in ("platform", "author", "from_date", "to_date", "thread_id", "repository")
        if getattr(args, key, None)
    }
    with open(str(settings.database) + ".agent.lock", "a") as lock:
        if not args.text_only:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("A model is busy; use --text-only or wait") from exc
            release_idle(settings.database)
        results = retriever.search(args.query, args.limit, filters, semantic=not args.text_only)
    if not results:
        print("No matching knowledge found.")
        return 0
    for index, result in enumerate(results, start=1):
        print(
            f"[{index}] {result['path']}#L{result['start_line']}-L{result['end_line']} "
            f"({result['match']}, score={result['score']:.3f})"
        )
        print(result["text"][:700].replace("\n", " "))
        print()
    return 0


def stream_notice(event):
    if event["type"] == "delta":
        print(event["text"], end="", flush=True)
    elif event["type"] == "generation_stats" and event["final"]:
        rate = event["tokens_per_second"]
        speed = "<0.1" if rate < 0.1 else f"{rate:.1f}"
        count = event["generated_tokens"]
        unit = "token" if count == 1 else "tokens"
        print(f"\n{speed} tok/s · {count} {unit}", file=sys.stderr, flush=True)
    elif event["type"] == "waiting" and event.get("phase") == "model_readiness":
        print(f"[resources] {event['reason']}", flush=True)
    elif event["type"] == "route":
        if event.get("response_mode") == "tool_guide":
            print(f"[tools] {event['reason']}")
        elif event.get("response_mode") == "approved_memory":
            print(f"[memory] Approved memory — {event['reason']}")
        elif event.get("response_mode") == "reviewed_project":
            print(f"[project] Reviewed project state — {event['reason']}")
        elif event.get("response_mode") == "continuation_clarification":
            print(f"[clarification] Topic needed — {event['reason']}")
        else:
            print(f"[model] {event['model']} — {event['reason']}")
            retrieval = event.get("retrieval") or {}
            if retrieval.get("mode") == "follow_up":
                query = " ".join(str(retrieval.get("query", "")).split())
                label = "Continuing: " + query
                display = label if len(label) <= 160 else label[:159] + "…"
                print(f"[context] {display}")
            elif retrieval.get("mode") == "follow_up_unresolved":
                print("[context] No previous topic available; name what to continue.")
    elif event["type"] == "sources" and event["sources"]:
        for source in event["sources"]:
            print(
                f"[{source['source_id']}] {source['path']}#L{source['start_line']}-L{source['end_line']}"
            )


def command_ask(settings: Settings, args: argparse.Namespace) -> int:
    agent = JarvisAgent.create(settings)
    conversation_id = args.conversation or agent.new_conversation(args.prompt[:80])
    print(f"[conversation {conversation_id}]")
    response = agent.ask(
        args.prompt,
        conversation_id,
        approve=lambda n, a: approval_prompt(n, a, settings.approval_timeout),
        on_tool=tool_notice,
        model=args.model,
        on_event=None if args.no_stream else stream_notice,
    )
    print(response if args.no_stream else "")
    return 0


def command_chat(settings: Settings, args: argparse.Namespace) -> int:
    agent = JarvisAgent.create(settings)
    conversation_id = args.conversation or agent.new_conversation()
    agent.database.conversation(conversation_id)
    print(f"JARVIS conversation {conversation_id}. /help for commands; /quit to leave.")
    while True:
        try:
            prompt = input("\nYou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye.")
            return 0
        if not prompt:
            continue
        if is_exit_command(prompt):
            print("Goodbye.")
            return 0
        if prompt == "/help":
            print(
                "/new  start a conversation\n/model NAME  select model (/model auto to reset)\n/quit  exit\nUse jarvis conversations list and jarvis chat --conversation ID to resume."
            )
            continue
        if prompt == "/new":
            conversation_id = agent.new_conversation()
            print(f"Conversation {conversation_id}")
            continue
        if prompt.startswith("/model "):
            args.model = prompt[7:].strip()
            if args.model == "auto":
                args.model = None
            continue
        try:
            print("\nJARVIS> ", end="", flush=True)
            response = agent.ask(
                prompt,
                conversation_id,
                approve=lambda n, a: approval_prompt(n, a, settings.approval_timeout),
                on_tool=tool_notice,
                model=args.model,
                on_event=None if args.no_stream else stream_notice,
            )
            print(response if args.no_stream else "")
        except (OllamaError, StreamError, ValueError, KeyboardInterrupt) as exc:
            print(f"\nTurn stopped: {exc or 'cancelled'}. Conversation saved.")


def command_memory(settings: Settings, args: argparse.Namespace) -> int:
    settings.initialize()
    database = Database(settings.database)
    if args.memory_command == "add":
        database.upsert_memory(args.key, args.value, source="cli")
        print(f"Stored memory: {args.key}")
    elif args.memory_command == "delete":
        print("Deleted." if database.delete_memory(args.key) else "Memory not found.")
    else:
        memories = database.list_memories()
        if not memories:
            print("No durable memories stored.")
        for item in memories:
            print(f"{item['key']}: {item['value']} ({item['source']})")
    return 0


def command_audit(settings: Settings, args: argparse.Namespace) -> int:
    settings.initialize()
    database = Database(settings.database)
    for item in database.recent_audit(args.limit):
        status = "ok" if item["success"] else "failed"
        approval = "approved" if item["approved"] else "denied"
        print(f"{item['created_at']} {item['tool_name']} {status}/{approval}")
        print(f"  args: {item['arguments']}")
        print(f"  result: {item['result_preview'][:300]}")
    return 0


def command_conversations(settings, args):
    database, _, _ = create_components(settings)
    if args.action == "list":
        for item in database.conversations():
            print(f"{item['id']:4}  {item['updated_at']}  {item['title']}")
    elif args.action == "rename":
        database.rename_conversation(args.id, args.title)
        print("Conversation renamed.")
    else:
        print(json.dumps(database.transcript(args.id), indent=2, ensure_ascii=False))
    return 0


def command_backup(settings, args):
    database, _, _ = create_components(settings)
    target = (
        Path(args.path)
        if args.path
        else settings.home / "backups" / ("manual-" + __import__("uuid").uuid4().hex + ".sqlite3")
    )
    if args.library:
        from .library_backup import backup_library

        if not args.path:
            target = target.with_suffix("")
        print(f"Verified library backup: {backup_library(settings, target)}")
    else:
        print(f"Verified database backup: {database.backup(target)}")
    return 0


def command_restore(_settings, args):
    backup = Path(args.backup).expanduser().absolute()
    destination = Path(args.destination_home).expanduser().absolute()
    if backup.is_dir():
        from .library_backup import restore_library

        restored = restore_library(backup, destination)
    else:
        restored = Database.restore(backup, destination)
    print(f"Restored database: {restored}")
    print(f"Use JARVIS_HOME={restored.parent} with your usual jarvis command.")
    return 0


def command_serve(settings, args):
    from .web import LocalServer, WebApp

    app = WebApp(JarvisAgent.create(settings))
    with LocalServer(("127.0.0.1", args.port), app) as server:
        app.preload_on_ac()
        url = server.origin + "/#token=" + app.token
        print(f"JARVIS {__version__} web interface: {server.origin}", flush=True)
        print(f"Open this private link in your browser: {url}", flush=True)
        print("Press Ctrl+C to stop.", flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


def command_guide(_settings: Settings, args: argparse.Namespace) -> int:
    from .guide import lookup

    try:
        print(lookup(args.question, ui=args.ui))
    except KeyboardInterrupt:
        print("Guide stopped.", file=sys.stderr)
        return 130
    return 0


def command_learn(settings, args):
    from . import qwen4_dataset
    from .personal_learning import PersonalLearning
    from .streaming import Cancelled

    settings.initialize()
    learner = PersonalLearning(settings, Database(settings.database))
    try:
        if args.learn_action == "preview":
            result = (
                qwen4_dataset.preview(learner, args.model)
                if args.model in qwen4.CHECKPOINTS
                else learner.preview(args.model)
            )
        elif args.learn_action == "export-qwen4":
            result = qwen4_dataset.export(learner, args.digest, args.model)
        elif args.learn_action == "status":
            result = learner.status()
        elif args.learn_action == "train":

            def progress(event):
                print(json.dumps(event), file=sys.stderr, flush=True)

            result = learner.train(args.digest, model=args.model, progress=progress)
        elif args.learn_action == "activate":
            result = learner.activate(args.id)
        elif args.learn_action == "rollback":
            result = learner.rollback()
        else:
            print(learner.ask(args.question, args.id, base=args.base, model=args.model)["answer"])
            return 0
    except (KeyboardInterrupt, Cancelled):
        print("Learning stopped.", file=sys.stderr)
        return 130
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    from .training_models import DEFAULT_TRAINING_MODEL, TRAINING_MODELS

    parser = argparse.ArgumentParser(prog="jarvis", description="Local-first personal AI assistant")
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init", help="Create the data directories").set_defaults(
        handler=command_init
    )
    subparsers.add_parser("doctor", help="Check configured models and token limits").set_defaults(
        handler=command_doctor
    )
    guide = subparsers.add_parser("guide", help="Suggest a JARVIS command or screen")
    guide.add_argument("--ui", action="store_true", help="Suggest a screen in the local dashboard")
    guide.add_argument("question", help="A question about a JARVIS command or screen")
    guide.set_defaults(handler=command_guide)

    learn = subparsers.add_parser("learn", help="Train and evaluate a local personal adapter")
    learn.set_defaults(handler=command_learn)
    learning = learn.add_subparsers(dest="learn_action", required=True)
    learning_preview = learning.add_parser(
        "preview", help="Preview approved examples and get a model-specific dataset digest"
    )
    learning_preview.add_argument(
        "--model", choices=[*TRAINING_MODELS, *qwen4.CHECKPOINTS], default=DEFAULT_TRAINING_MODEL
    )
    learning_export = learning.add_parser("export-qwen4", help="Save a reviewed dataset for Qwen 4")
    learning_export.add_argument(
        "--digest", required=True, help="Dataset digest from the Qwen 4 preview"
    )
    learning_export.add_argument(
        "--model",
        choices=qwen4.CHECKPOINTS,
        default=qwen4.MODEL,
        help="Qwen 4 checkpoint selected in learn preview (defaults to stock Qwen 4)",
    )
    learning.add_parser("status", help="List local adapter versions and their evaluations")
    training = learning.add_parser("train", help="Train a candidate from the previewed examples")
    training.add_argument("--digest", required=True, help="Dataset digest from learn preview")
    training.add_argument("--model", choices=TRAINING_MODELS, default=DEFAULT_TRAINING_MODEL)
    activate = learning.add_parser("activate", help="Select a verified candidate adapter")
    activate.add_argument("id")
    learning.add_parser("rollback", help="Switch to the previous adapter version")
    learn_ask = learning.add_parser("ask", help="Ask the active adapter or the unmodified base")
    learn_models = learn_ask.add_mutually_exclusive_group()
    learn_models.add_argument("--id", help="Use a candidate adapter for this question only")
    learn_models.add_argument("--base", action="store_true", help="Use an unmodified base model")
    learn_ask.add_argument(
        "--model", choices=TRAINING_MODELS, help="Select a checkpoint with --base"
    )
    learn_ask.add_argument("question")

    ingest = subparsers.add_parser("ingest", help="Ingest a file or directory")
    ingest.add_argument("path")
    ingest.add_argument("--force", action="store_true")
    ingest.set_defaults(handler=command_ingest)

    importer = subparsers.add_parser("import", help="Preserve and sort an export or document")
    importer.add_argument("path")
    importer.add_argument("--retry", action="store_true")
    importer.set_defaults(handler=command_import)
    inbox = subparsers.add_parser("inbox", help="Manage the automatic import inbox")
    inbox.add_argument("action", choices=["list", "scan", "watch", "embed", "coverage"])
    inbox.set_defaults(handler=command_import)

    search = subparsers.add_parser("search", help="Search ingested knowledge")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=5)
    for field in ("platform", "author", "from-date", "to-date", "thread-id", "repository"):
        search.add_argument("--" + field)
    search.add_argument(
        "--text-only", action="store_true", help="Search without loading an embedding model"
    )
    search.set_defaults(handler=command_search)

    ask = subparsers.add_parser("ask", help="Ask one question")
    ask.add_argument("prompt")
    ask.add_argument("--conversation", type=int)
    ask.add_argument("--model", help="Override automatic routing with an installed model")
    ask.add_argument("--no-stream", action="store_true")
    ask.set_defaults(handler=command_ask)

    chat = subparsers.add_parser("chat", help="Start or resume an interactive chat")
    chat.add_argument("--conversation", type=int)
    chat.add_argument("--model")
    chat.add_argument("--no-stream", action="store_true")
    chat.set_defaults(handler=command_chat)
    serve = subparsers.add_parser("serve", help="Start the local web interface")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument(
        "--open", action="store_true", help="Open your browser with the private access link"
    )
    serve.set_defaults(handler=command_serve)
    backup = subparsers.add_parser("backup", help="Create a consistent SQLite backup")
    backup.add_argument("path", nargs="?")
    backup.add_argument(
        "--library",
        action="store_true",
        help="Include retained import originals in a portable directory",
    )
    backup.set_defaults(handler=command_backup)
    restore = subparsers.add_parser("restore", help="Restore a backup into a NEW data directory")
    restore.add_argument("backup")
    restore.add_argument("--destination-home", required=True)
    restore.set_defaults(handler=command_restore)
    migrate = subparsers.add_parser("migrate", help="Back up and migrate the database if needed")
    migrate.set_defaults(handler=command_init)
    conversations = subparsers.add_parser(
        "conversations", help="List, rename, or export conversations"
    )
    conversation_actions = conversations.add_subparsers(dest="action", required=True)
    conversation_actions.add_parser("list").set_defaults(handler=command_conversations)
    rename = conversation_actions.add_parser("rename")
    rename.add_argument("id", type=int)
    rename.add_argument("title")
    rename.set_defaults(handler=command_conversations)
    export = conversation_actions.add_parser("export")
    export.add_argument("id", type=int)
    export.set_defaults(handler=command_conversations)

    memory = subparsers.add_parser("memory", help="Manage durable memory")
    memory_subparsers = memory.add_subparsers(dest="memory_command", required=True)
    memory_subparsers.add_parser("list").set_defaults(handler=command_memory)
    add_memory = memory_subparsers.add_parser("add")
    add_memory.add_argument("key")
    add_memory.add_argument("value")
    add_memory.set_defaults(handler=command_memory)
    delete_memory = memory_subparsers.add_parser("delete")
    delete_memory.add_argument("key")
    delete_memory.set_defaults(handler=command_memory)

    audit = subparsers.add_parser("audit", help="Show recent tool activity")
    audit.add_argument("--limit", type=int, default=25)
    audit.set_defaults(handler=command_audit)
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        status = args.handler(Settings.from_env(), args)
    except (ValueError, FileNotFoundError, PermissionError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        status = 2
    except (OllamaError, StreamError, RuntimeError, sqlite3.Error) as exc:
        print(f"JARVIS error: {exc}", file=sys.stderr)
        status = 1
    except KeyboardInterrupt:
        print("\nStopped. Conversation saved.", file=sys.stderr)
        status = 130
    raise SystemExit(status)


if __name__ == "__main__":
    main()
