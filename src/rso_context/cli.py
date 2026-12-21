from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from . import __version__
from .audit import (
    VALIDATION_RESULTS,
    agent_inbox,
    audit_answer,
    pending_validations,
    propose_claim,
    record_validation,
    resolve_claim_id,
    validate_graph,
)
from .config import Limits, automatic_discovery_roots, default_db_path
from .db import SCHEMA_REVISION, SCHEMA_VERSION, Database, read_schema_revision, read_schema_version
from .discovery import discover_project_paths
from .identity import project_explanation, register_project, resolve_existing_project
from .admin import serve_admin
from .ingest import ingest_project, use_workspace
from .mcp_contract import bounded_folder_refusal, path_is_within_root, resolve_bounded
from .mcp_setup import CLIENTS as MCP_SETUP_CLIENTS
from .pointers import compact_pointers
from .check import CHECK_SCHEMA, check_questions, explain_check, fit_check
from .compact import compact_packet
from .replay import replay_runs
from .query import query_context
from .resume import resume_context
from .run_budget import clear_budget, get_budget, set_budget


def _print(value: object) -> None:
    # ASCII JSON survives native-command decoding in Windows PowerShell 5.1.
    # JSON parsers restore Unicode escapes, including non-BMP characters.
    print(json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True))


STDIO_STARTUP_ERROR_CODE = -32099


def _emit_stdio_startup_failure(error: BaseException) -> None:
    """Tell a stdio client why the server is not starting.

    A client that only watches stdout cannot tell a crash from a hang. The
    process writes its reason to stderr and exits, the client waits out its own
    timeout, and the failure is reported as a timeout rather than as whatever
    actually went wrong. One JSON-RPC error frame makes the reason visible on
    the channel the client is already reading. id is null because this happens
    before any request has been read.
    """
    frame = {
        "jsonrpc": "2.0",
        "id": None,
        "error": {
            "code": STDIO_STARTUP_ERROR_CODE,
            "message": f"rso-context cannot start: {error}",
            "data": {"type": type(error).__name__},
        },
    }
    try:
        print(json.dumps(frame, ensure_ascii=True, sort_keys=True), flush=True)
    except Exception:
        # stdout is already unusable; the stderr JSON from main() is all we have.
        pass


def _db_path(args: argparse.Namespace) -> str:
    return args.db if args.db else str(default_db_path())


def _database(args: argparse.Namespace) -> Database:
    database = Database(_db_path(args))
    database.initialize()
    return database


def _limits(args: argparse.Namespace) -> Limits:
    return Limits(
        max_file_bytes=getattr(args, "max_file_bytes", Limits.max_file_bytes),
        max_files_per_project=getattr(args, "max_files", Limits.max_files_per_project),
        max_projects=getattr(args, "max_projects", Limits.max_projects),
        max_discovery_depth=getattr(args, "max_depth", Limits.max_discovery_depth),
        chunk_characters=getattr(args, "chunk_characters", Limits.chunk_characters),
        query_limit=getattr(args, "limit", Limits.query_limit),
        query_token_budget=getattr(args, "token_budget", Limits.query_token_budget),
    )


def command_init(args: argparse.Namespace) -> int:
    database = _database(args)
    _print({"status": "initialized", "version": __version__, "database": str(database.path)})
    return 0


def _roots(args: argparse.Namespace) -> list[Path]:
    if getattr(args, "roots", None):
        return [Path(root).expanduser().resolve() for root in args.roots]
    return automatic_discovery_roots()


def _bounded_check(value: str | Path, args: argparse.Namespace, typed: str | Path | None = None):
    """(resolved path, refusal or None). typed is what the user typed, for mapped drives."""
    path = resolve_bounded(value)
    if getattr(args, "allow_broad", False):
        return path, None
    return path, bounded_folder_refusal(path, typed=value if typed is None else typed)


def _bounded_path(value: str | Path, args: argparse.Namespace, typed: str | Path | None = None) -> str | None:
    """Resolve a folder the user named; None when too broad and --allow-broad is not set."""
    path, what = _bounded_check(value, args, typed)
    return None if what else str(path)


def _require_bounded(value: str | Path, args: argparse.Namespace) -> str:
    """Same bounded-folder rule the MCP tools apply; the error goes through main()."""
    path, what = _bounded_check(value, args)
    if what:
        raise ValueError(
            f"Refusing {what} as a project folder: {path}. "
            "Pass the project folder itself, or --allow-broad to override."
        )
    return str(path)


def _stored_paths(database, args: argparse.Namespace) -> tuple[list[str], list[str]]:
    """Every registered alias path the rule allows, and the ones it skipped."""
    with database.connect() as connection:
        stored = [
            row[0]
            for row in connection.execute(
                "SELECT DISTINCT resolved_path FROM project_aliases WHERE resolved_path IS NOT NULL "
                "ORDER BY resolved_path"
            )
        ]
    allowed, skipped = [], []
    for path in stored:
        try:
            ok = _bounded_path(path, args) is not None
        except (OSError, RuntimeError, ValueError):
            ok = False
        (allowed if ok else skipped).append(path)
    return allowed, skipped


def _discover_and_register(database, roots, args, agent):
    """Register discovered projects, leaving out folders the bounded-folder rule refuses."""
    registrations = []
    typed_roots = [str(root) for root in (getattr(args, "roots", None) or [])]
    for path in discover_project_paths(roots, max_depth=args.max_depth, max_projects=args.max_projects):
        try:
            typed = next((t for t in typed_roots if path_is_within_root(resolve_bounded(t), path)), None)
            if _bounded_path(path, args, typed=typed) is None:
                continue
            registrations.append(register_project(database, path, agent=agent))
        except (OSError, RuntimeError, ValueError):
            continue
    return registrations


def command_discover(args: argparse.Namespace) -> int:
    database = _database(args)
    roots = _roots(args)
    registrations = _discover_and_register(database, roots, args, args.agent)
    _print(
        {
            "roots": [str(root) for root in roots],
            "projects": registrations,
            "project_count": len(registrations),
        }
    )
    return 0


def command_bootstrap(args: argparse.Namespace) -> int:
    database = _database(args)
    roots = _roots(args)
    registrations = _discover_and_register(database, roots, args, args.agent)
    results = []
    seen_paths: set[str] = set()
    for registration in registrations:
        path = str(registration["identity"]["resolved_path"])
        if path.casefold() in seen_paths:
            continue
        seen_paths.add(path.casefold())
        results.append(
            ingest_project(
                database,
                path,
                agent=args.agent,
                limits=_limits(args),
            )
        )
    _print(
        {
            "status": "bootstrapped",
            "roots": [str(root) for root in roots],
            "projects_discovered": len(registrations),
            "projects_ingested": len(results),
            "results": results,
            "stats": database.stats(),
        }
    )
    return 0


def command_register(args: argparse.Namespace) -> int:
    database = _database(args)
    _print(
        register_project(
            database,
            _require_bounded(args.path, args),
            agent=args.agent,
            external_id=args.external_id,
            scope=args.scope,
        )
    )
    return 0


def command_ingest(args: argparse.Namespace) -> int:
    database = _database(args)
    results = []
    skipped: list[str] = []
    if args.all:
        paths, skipped = _stored_paths(database, args)
    else:
        paths = [_require_bounded(args.path or Path.cwd(), args)]
    for path in paths:
        if Path(path).is_dir():
            results.append(
                ingest_project(
                    database, path, agent=args.agent, limits=_limits(args),
                    with_graph=getattr(args, "with_graph", False),
                )
            )
    summary = {"results": results, "count": len(results)}
    if skipped:
        summary["skipped_broad"] = skipped
    _print(summary)
    return 0



def command_use(args: argparse.Namespace) -> int:
    """Agent one-shot: register, incremental ingest, resume. Humans should not run this by hand."""
    database = _database(args)
    path = _require_bounded(args.path or Path.cwd(), args)
    ingest = use_workspace(database, path, agent=args.agent, limits=_limits(args))
    packet = resume_context(
        database,
        path=path,
        agent=args.agent,
        limit=getattr(args, "limit", 8),
    )
    _print({"schema": "rso-context-use/v1", "ingest": ingest, "resume": packet})
    return 0


def command_resume(args: argparse.Namespace) -> int:
    database = _database(args)
    packet = resume_context(
        database,
        path=args.path,
        agent=args.agent,
        limit=args.limit,
    )
    _print(packet)
    return 0


def command_query(args: argparse.Namespace) -> int:
    database = _database(args)
    packet = query_context(
        database,
        args.query,
        path=args.path,
        project_id=args.project_id,
        agent=args.agent,
        limit=args.limit,
        token_budget=args.token_budget,
        use_cache=not args.no_cache,
        run_budget=args.run_budget,
        include_graph=getattr(args, "graph", False),
    )
    if not getattr(args, "full", False):
        packet = compact_packet(packet, byte_budget=getattr(args, "byte_budget", Limits.compact_byte_budget))
    _print(packet)
    return 0


def command_run_budget(args: argparse.Namespace) -> int:
    database = _database(args)
    project = resolve_existing_project(database, path=args.path, project_id=None)
    project_id = str(project["id"])
    with database.transaction() as connection:
        if args.clear:
            result = clear_budget(connection, project_id, args.agent)
        elif args.set_value is not None:
            result = set_budget(connection, project_id, args.agent, args.set_value)
        else:
            result = get_budget(connection, project_id, args.agent)
    _print(
        {
            "remaining": result["remaining"],
            "initial": result["initial"],
            "project_id": project_id,
            "agent": args.agent,
        }
    )
    return 0


def command_propose(args: argparse.Namespace) -> int:
    database = _database(args)
    _print(
        propose_claim(
            database,
            args.text,
            agent=args.agent,
            path=args.path,
            project_id=args.project_id,
        )
    )
    return 0


def command_pending(args: argparse.Namespace) -> int:
    database = _database(args)
    _print(
        pending_validations(
            database,
            agent=args.agent,
            path=args.path,
            project_id=None,
            all_projects=args.path is None,
        )
    )
    return 0


def command_inbox(args: argparse.Namespace) -> int:
    database = _database(args)
    _print(
        agent_inbox(
            database,
            path=args.path,
            topic=args.topic,
            limit=args.limit,
            all_projects=args.path is None,
        )
    )
    return 0


def command_watch(args: argparse.Namespace) -> int:
    """Watch a registered folder. Do not scan a user profile."""
    database = _database(args)
    iteration = 0
    agent = getattr(args, "agent", None) or "observer"
    bounded = getattr(args, "path", None)
    while True:
        iteration += 1
        results = []
        skipped: list[str] = []
        if bounded:
            path = _require_bounded(bounded, args)
            resolve_existing_project(database, path=path)
            if Path(path).is_dir():
                results.append(ingest_project(database, path, agent=agent, limits=_limits(args)))
        else:
            if iteration == 1 or iteration % args.discover_every == 0:
                _discover_and_register(database, _roots(args), args, agent)
            paths, skipped = _stored_paths(database, args)
            for path in paths:
                if Path(path).is_dir():
                    results.append(ingest_project(database, path, agent=agent, limits=_limits(args)))
        changed = sum(1 for result in results if result["changed"])
        summary = {"iteration": iteration, "projects": len(results), "changed_projects": changed}
        if skipped:
            summary["skipped_broad"] = skipped
        _print(summary)
        if args.once:
            return 0
        time.sleep(max(1.0, args.interval))


def command_stats(args: argparse.Namespace) -> int:
    _print(_database(args).stats())
    return 0


def command_explain_project(args: argparse.Namespace) -> int:
    path = _require_bounded(args.path or Path.cwd(), args)
    _print(project_explanation(_database(args), path))
    return 0


def command_validate(args: argparse.Namespace) -> int:
    result = validate_graph(_database(args), project_id=args.project_id)
    _print(result)
    return 0 if result["result"] == "pass" else 1


def command_record_validation(args: argparse.Namespace) -> int:
    if args.details and args.details_file:
        raise ValueError("Provide only one of --details or --details-file")
    if args.details_file:
        raw_details = Path(args.details_file).read_text(encoding="utf-8")
    else:
        raw_details = args.details or "{}"
    details = json.loads(raw_details)
    if not isinstance(details, dict):
        raise ValueError("Validation details must be a JSON object")
    if getattr(args, "evidence", None):
        details.setdefault("evidence", args.evidence)
    database = _database(args)
    claim_id = resolve_claim_id(
        database,
        args.claim_id,
        text=getattr(args, "text", None),
        path=getattr(args, "path", None),
        project_id=getattr(args, "project_id", None),
    )
    _print(
        record_validation(
            database,
            claim_id,
            validator=args.validator,
            result=args.result,
            details=details,
            agent=getattr(args, "agent", None),
        )
    )
    return 0


def command_cleanup_projects(args: argparse.Namespace) -> int:
    from .cleanup import apply_cleanup, plan_cleanup

    database = _database(args)
    if not args.apply:
        _print(plan_cleanup(database))
        return 0
    if not args.yes:
        raise ValueError(
            "--apply changes the ledger. Back it up first, review the dry run, then add --yes."
        )
    _print(
        apply_cleanup(
            database,
            merge=args.only in (None, "merge"),
            prune=args.only in (None, "prune"),
            include_protected=args.include_protected,
            project_ids=args.project_id or None,
            batch_rows=args.batch_rows,
            pause_seconds=args.pause_ms / 1000.0,
            progress=lambda message: print(message, file=sys.stderr, flush=True),
        )
    )
    return 0


def command_prune_orphans(args: argparse.Namespace) -> int:
    from .prune import plan_orphans, prune_orphans

    database = _database(args)
    if not args.apply:
        _print(plan_orphans(database))
        return 0
    if not args.yes:
        raise ValueError("--apply changes the ledger. Back it up first, review the dry run, then add --yes.")
    _print(
        prune_orphans(
            database,
            batch_rows=args.batch_rows,
            pause_seconds=args.pause_ms / 1000.0,
            progress=lambda message: print(message, file=sys.stderr, flush=True),
        )
    )
    return 0


def compact_estimate(database) -> dict[str, object]:
    database.initialize()
    connection = database.connect()
    try:
        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        pages = connection.execute("PRAGMA page_count").fetchone()[0]
        free = connection.execute("PRAGMA freelist_count").fetchone()[0]
    finally:
        connection.close()
    return {
        "database_bytes": page_size * pages,
        "free_bytes": page_size * free,
        "estimated_bytes_after": page_size * (pages - free),
        "free_fraction": round(free / pages, 4) if pages else 0.0,
    }


def command_compact(args: argparse.Namespace) -> int:
    database = _database(args)
    estimate = compact_estimate(database)
    warning = (
        "VACUUM rewrites the whole ledger and holds an exclusive lock until it finishes; "
        "every other RSO tool will see 'database is locked' meanwhile. It needs free disk "
        "space of about the database size. Back up first and run it when nothing else is using RSO."
    )
    if not args.yes:
        _print({"schema": "rso-compact/v1", "mode": "dry_run", "warning": warning, **estimate,
                "note": "Nothing changed. Re-run with --yes to VACUUM."})
        return 0
    print(warning, file=sys.stderr, flush=True)
    started = time.monotonic()
    connection = database.connect()
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.execute("VACUUM")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()
    after = compact_estimate(database)
    _print({"schema": "rso-compact/v1", "mode": "applied", "before": estimate, "after": after,
            "elapsed_seconds": round(time.monotonic() - started, 1)})
    return 0


def command_usage(args: argparse.Namespace) -> int:
    database = _database(args)
    database.initialize()
    clauses, params = [], []
    if args.since:
        clauses.append("r.created_at >= ?")
        params.append(args.since)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    with database.connect() as connection:
        rows = connection.execute(
            "SELECT COALESCE(r.agent, '(unrecorded)') AS agent, p.display_name AS project, "
            "COUNT(*) AS runs, ROUND(AVG(r.elapsed_ms)) AS avg_ms, MAX(r.created_at) AS last_run "
            f"FROM runs r JOIN projects p ON p.id=r.project_id{where} "
            "GROUP BY 1, 2 ORDER BY runs DESC",
            params,
        ).fetchall()
    _print({"schema": "rso-usage/v1", "since": args.since, "rows": [dict(row) for row in rows]})
    return 0


def command_audit(args: argparse.Namespace) -> int:
    if args.answer_file:
        answer = Path(args.answer_file).read_text(encoding="utf-8")
    elif args.answer is not None:
        answer = args.answer
    else:
        raise ValueError("Provide --answer or --answer-file")
    _print(
        audit_answer(
            _database(args),
            args.request,
            answer,
            path=args.path,
            project_id=args.project_id,
            agent=args.agent,
            token_budget=args.token_budget,
        )
    )
    return 0


def command_explain(args: argparse.Namespace) -> int:
    database = _database(args)
    with database.connect() as connection:
        row = connection.execute(
            "SELECT id,project_id,query_text,corpus_version,config_json,packet_json,packet_hash,"
            "elapsed_ms,created_at FROM runs WHERE packet_hash=? ORDER BY created_at DESC LIMIT 1",
            (args.packet_hash,),
        ).fetchone()
    if row is None:
        raise ValueError(f"Unknown packet hash: {args.packet_hash}")
    result = dict(row)
    result["config"] = json.loads(result.pop("config_json"))
    result["packet"] = json.loads(result.pop("packet_json"))
    if result["packet"].get("schema") == CHECK_SCHEMA:
        with database.connect() as connection:
            result["packet"] = explain_check(connection, result["packet"])
    _print(result)
    return 0


def command_check(args: argparse.Namespace) -> int:
    database = _database(args)
    if args.questions == "-":
        raw = sys.stdin.read()
    else:
        raw = Path(args.questions).read_text(encoding="utf-8")
    result = check_questions(
        database,
        raw,
        path=args.path,
        project_id=args.project_id,
        agent=args.agent,
        limit=args.limit,
    )
    if args.byte_budget is not None:
        result = fit_check(result, args.byte_budget)
    _print(result)
    return 0


def command_replay(args: argparse.Namespace) -> int:
    database = _database(args)
    result = replay_runs(
        database,
        path=args.path,
        project_id=args.project_id,
        agent=args.agent,
        limit=args.limit,
        include_historical=args.include_historical,
    )
    _print(result)
    # Corpus churn is not a regression; only algorithmic drift fails the command.
    return 1 if result["counts"]["drifted_algorithmic"] else 0


def command_doctor(args: argparse.Namespace) -> int:
    from .mcp_runtime import runtime_status
    from .mcp_setup import inspect_clients

    timings: dict[str, float] = {}

    def timed(label, fn):
        started = time.perf_counter()
        try:
            return fn()
        finally:
            timings[label] = round((time.perf_counter() - started) * 1000, 1)

    database = _database(args)
    checks: dict[str, object] = {
        "python": sys.version.split()[0],
        "git": timed("git", _found_git),
        "database": str(database.path),
        "automatic_roots": [str(path) for path in automatic_discovery_roots()],
    }
    if database.path.exists():
        checks["database_bytes"] = database.path.stat().st_size
    with database.connect() as connection:
        checks["sqlite"] = sqlite3.sqlite_version
        checks["schema_version"] = read_schema_version(connection)
        checks["code_schema_version"] = SCHEMA_VERSION
        checks["schema_revision"] = read_schema_revision(connection)
        checks["code_schema_revision"] = SCHEMA_REVISION
        # A full quick_check reads every page: minutes on a multi-GB ledger. It
        # runs only with --integrity; the default reads the header and schema.
        if getattr(args, "integrity", False):
            checks["quick_check"] = timed(
                "quick_check", lambda: connection.execute("PRAGMA quick_check").fetchone()[0]
            )
            checks["integrity"] = "quick_check"
        else:
            def header_check() -> str:
                connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
                connection.execute("PRAGMA schema_version").fetchone()
                return "ok"

            checks["quick_check"] = timed("header", header_check)
            checks["integrity"] = "header_only (run `doctor --integrity` for a full quick_check)"
        try:
            timed(
                "fts5",
                lambda: connection.execute(
                    "SELECT 1 FROM chunk_fts WHERE chunk_fts MATCH 'test' LIMIT 1"
                ).fetchone(),
            )
            checks["fts5"] = True
        except sqlite3.OperationalError as error:
            checks["fts5"] = False
            checks["fts5_error"] = str(error)
    checks["warnings"] = timed("health", lambda: ledger_health_warnings(database))
    checks["mcp"] = timed("mcp_runtime", runtime_status)
    checks["mcp_clients"] = timed("mcp_clients", inspect_clients)
    checks["ready"] = checks["quick_check"] == "ok" and checks["fts5"] is True and checks["git"] is not None
    checks["timings_ms"] = timings
    _print(checks)
    return 0 if checks["ready"] else 1



def command_record_decision(args: argparse.Namespace) -> int:
    from .decisions import record_decision

    database = _database(args)
    _print(
        record_decision(
            args.path or Path.cwd(),
            title=args.title,
            decision=args.decision,
            author=args.author,
            source=args.source,
            day=args.date,
            ingest=args.ingest,
            database=database,
        )
    )
    return 0


def ledger_health_warnings(database: Database) -> list[dict[str, object]]:
    """Actionable maintenance warnings. Read-only; never fails doctor."""
    from .cleanup import plan_cleanup
    from .prune import plan_orphans

    warnings: list[dict[str, object]] = []
    if not database.path.exists():
        return warnings
    try:
        with database.connect() as connection:
            total = int(connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
            from .db import chunk_fts_is_contentless

            contentless = chunk_fts_is_contentless(connection)
        orphans = plan_orphans(database)
        superseded = int(orphans["superseded_chunks"])
        prunable = int(orphans["prunable_chunks"])
        if total and superseded / total > 0.30:
            warnings.append({
                "code": "orphan_chunks",
                "message": (
                    f"{superseded} of {total} chunks ({superseded / total:.0%}) belong to superseded file "
                    f"versions; {prunable} can be pruned. Back up, then run prune-orphans --apply --yes."
                ),
                "superseded_chunks": superseded,
                "total_chunks": total,
                "prunable_chunks": prunable,
            })
        cleanup = plan_cleanup(database)
        groups = int(cleanup["summary"]["merge_groups"])
        if groups:
            warnings.append({
                "code": "duplicate_projects",
                "message": (
                    f"{groups} duplicate project group(s) found. Review with cleanup-projects, "
                    "then merge with cleanup-projects --apply --yes after a backup."
                ),
                "merge_groups": groups,
            })
        size = database.path.stat().st_size
        if size > 1024 ** 3 and prunable:
            warnings.append({
                "code": "large_database",
                "message": (
                    f"The ledger is {size / 1024 ** 3:.2f} GB and holds {prunable} prunable chunks. "
                    "Back up, run prune-orphans --apply --yes, then compact --yes when idle."
                ),
                "database_bytes": size,
            })
        if contentless is False:
            warnings.append({
                "code": "fts_stores_text_copy",
                "message": "chunk_fts stores a second copy of indexed text (ledger created before contentless FTS).",
            })
    except (sqlite3.Error, OSError, ValueError, KeyError) as error:
        warnings.append({"code": "health_check_failed", "message": str(error)})
    return warnings


def command_compact_pointers(args: argparse.Namespace) -> int:
    database = _database(args)
    _print(compact_pointers(database))
    return 0


def command_admin(args: argparse.Namespace) -> int:
    database = _database(args)
    serve_admin(database, port=args.port, validator=getattr(args, "validator", None))
    return 0


def _mcp_argv(args: argparse.Namespace, roots: list[str] | None = None) -> list[str]:
    argv = ["--db", _db_path(args), "mcp"]
    for root in (roots if roots is not None else (args.roots or [])):
        argv.extend(["--root", str(root)])
    if getattr(args, "strict_roots", False):
        argv.append("--strict-roots")
    return argv


def _found_git() -> str | None:
    from .config import git_executable

    found = git_executable()
    return found if found != "git" or shutil.which("git") else None


def command_mcp(args: argparse.Namespace) -> int:
    from .mcp_runtime import current_sdk_status, install_runtime, runtime_status, serve_via_runtime

    if args.install_runtime:
        _print(install_runtime())
        return 0
    if args.status:
        _print(runtime_status())
        return 0
    if args.setup or args.remove:
        from .mcp_setup import remove_client, setup_all, setup_client

        if not args.client:
            raise ValueError(
                "mcp --setup/--remove requires --client "
                + ", ".join((*MCP_SETUP_CLIENTS, "all"))
            )
        if args.client == "all":
            if args.config:
                raise ValueError("--config names one host's file; it cannot be combined with --client all")
            if args.remove:
                _print({
                    "schema": "rso-mcp-setup-all/v1",
                    "results": [remove_client(client) for client in MCP_SETUP_CLIENTS],
                })
            else:
                _print(setup_all(args.roots, strict_roots=args.strict_roots))
            return 0
        if args.remove:
            _print(remove_client(args.client, config=args.config))
        else:
            _print(setup_client(args.client, args.roots, config=args.config, strict_roots=args.strict_roots))
        return 0
    from .mcp_contract import resolve_launch_roots

    try:
        roots = [
            str(path)
            for path in resolve_launch_roots(args.roots, strict=args.strict_roots)
        ]
        db_path = _db_path(args)
        status = current_sdk_status()
        if not status["usable"] and os.environ.get("RSO_MCP_IN_RUNTIME") != "1":
            return serve_via_runtime(_mcp_argv(args, roots))
        from .mcp_server import serve_stdio
    except Exception as error:
        _emit_stdio_startup_failure(error)
        raise
    serve_stdio(db_path=db_path, roots=roots, strict_roots=args.strict_roots)
    return 0


def _add_common_limits(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--max-file-bytes", type=int, default=Limits.max_file_bytes)
    parser.add_argument("--max-files", type=int, default=Limits.max_files_per_project)
    parser.add_argument("--chunk-characters", type=int, default=Limits.chunk_characters)


def _add_allow_broad(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--allow-broad",
        action="store_true",
        help="Skip the refusal of a profile, system, credentials or filesystem-root folder",
    )


def _add_discovery(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("roots", nargs="*", help="Optional roots; automatic roots are used when omitted")
    parser.add_argument("--max-depth", type=int, default=Limits.max_discovery_depth)
    parser.add_argument("--max-projects", type=int, default=Limits.max_projects)
    _add_allow_broad(parser)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rso-context", description="Local agent-independent context graph")
    # Resolved on use, not here: default_db_path() needs a home directory, and
    # building the parser happens before main() can turn that into a clean error.
    parser.add_argument("--db", default=None, help="SQLite database path")
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="Initialize the database")
    init_parser.set_defaults(function=command_init)

    discover_parser = subparsers.add_parser("discover", help="Discover and register projects")
    _add_discovery(discover_parser)
    discover_parser.add_argument("--agent", default="observer")
    discover_parser.set_defaults(function=command_discover)

    bootstrap_parser = subparsers.add_parser("bootstrap", help="Discover projects and build the initial graph")
    _add_discovery(bootstrap_parser)
    _add_common_limits(bootstrap_parser)
    bootstrap_parser.add_argument("--agent", default="observer")
    bootstrap_parser.set_defaults(function=command_bootstrap)

    register_parser = subparsers.add_parser("register", help="Register an agent workspace alias")
    register_parser.add_argument("--path", default=str(Path.cwd()))
    register_parser.add_argument("--agent", required=True)
    _add_allow_broad(register_parser)
    register_parser.add_argument("--external-id")
    register_parser.add_argument("--scope", choices=["project", "domain", "shared"], default="project")
    register_parser.set_defaults(function=command_register)

    ingest_parser = subparsers.add_parser("ingest", help="Incrementally ingest one or all registered projects")
    ingest_parser.add_argument("--path")
    ingest_parser.add_argument("--all", action="store_true")
    _add_allow_broad(ingest_parser)
    ingest_parser.add_argument("--agent", default="observer")
    ingest_parser.add_argument(
        "--with-graph",
        action="store_true",
        help="Also write graph nodes and edges (contains, topics, code symbols). Off by default.",
    )
    _add_common_limits(ingest_parser)
    ingest_parser.set_defaults(function=command_ingest)


    use_parser = subparsers.add_parser(
        "use", help="Agent one-shot: ingest a bounded workspace and return a resume packet"
    )
    use_parser.add_argument("--path", default=str(Path.cwd()))
    use_parser.add_argument("--agent", required=True)
    use_parser.add_argument("--limit", type=int, default=8)
    _add_allow_broad(use_parser)
    _add_common_limits(use_parser)
    use_parser.set_defaults(function=command_use)

    resume_parser = subparsers.add_parser(
        "resume", help="Return a compact resume packet for an existing project"
    )
    resume_parser.add_argument("--path")
    resume_parser.add_argument("--agent", default="unknown")
    resume_parser.add_argument("--limit", type=int, default=8)
    resume_parser.set_defaults(function=command_resume)

    query_parser = subparsers.add_parser("query", help="Return a deterministic context packet")
    query_parser.add_argument("query")
    query_parser.add_argument("--path")
    query_parser.add_argument("--project-id")
    query_parser.add_argument("--agent", default="unknown")
    query_parser.add_argument("--limit", type=int, default=Limits.query_limit)
    query_parser.add_argument("--token-budget", type=int, default=Limits.query_token_budget)
    query_parser.add_argument("--no-cache", action="store_true")
    query_parser.add_argument("--run-budget", type=int, dest="run_budget")
    query_parser.add_argument(
        "--compact",
        action="store_true",
        help="Compact rso-mcp-packet/v1 output (the default; kept for old scripts)",
    )
    query_parser.add_argument(
        "--full",
        action="store_true",
        help="Return the full rso-context-packet/v2 instead of the compact packet",
    )
    query_parser.add_argument(
        "--graph",
        action="store_true",
        help="Include matching graph nodes in the packet (off by default)",
    )
    query_parser.add_argument(
        "--byte-budget",
        type=int,
        default=Limits.compact_byte_budget,
        help="Max ASCII JSON bytes for the compact packet (MCP default too)",
    )
    query_parser.set_defaults(function=command_query)

    run_budget_parser = subparsers.add_parser(
        "run-budget", help="Show or reset the remaining run budget for an agent"
    )
    run_budget_parser.add_argument("--agent", required=True)
    run_budget_parser.add_argument("--path", default=str(Path.cwd()))
    run_budget_group = run_budget_parser.add_mutually_exclusive_group()
    run_budget_group.add_argument("--set", type=int, dest="set_value", metavar="N")
    run_budget_group.add_argument("--clear", action="store_true", help="Remove the budget; queries are not counted")
    run_budget_parser.set_defaults(function=command_run_budget)

    propose_parser = subparsers.add_parser(
        "propose", help="File a proposed claim without attaching evidence"
    )
    propose_parser.add_argument("text")
    propose_parser.add_argument("--agent", required=True)
    propose_parser.add_argument("--path")
    propose_parser.add_argument("--project-id")
    propose_parser.set_defaults(function=command_propose)

    pending_parser = subparsers.add_parser(
        "pending", help="List claims waiting for a named validation"
    )
    pending_parser.add_argument("--agent")
    pending_parser.add_argument("--path")
    pending_parser.set_defaults(function=command_pending)

    inbox_parser = subparsers.add_parser(
        "inbox", help="List open RSO-CARD/v1 coordination proposals"
    )
    inbox_parser.add_argument(
        "--path", help="Project folder. Without --path, list open cards across all registered projects."
    )
    inbox_parser.add_argument("--topic")
    inbox_parser.add_argument("--limit", type=int, default=50)
    inbox_parser.set_defaults(function=command_inbox)

    decision_parser = subparsers.add_parser(
        "record-decision",
        help="Write a dated, attributed decision record under docs/decisions/",
    )
    decision_parser.add_argument("--path", help="Project workspace (default: current folder)")
    decision_parser.add_argument("--title", required=True)
    decision_parser.add_argument("--decision", required=True)
    decision_parser.add_argument("--author", required=True)
    decision_parser.add_argument("--source", help="Where the decision came from, e.g. Relay message id")
    decision_parser.add_argument("--date", help="ISO date (default: today)")
    decision_parser.add_argument("--ingest", action="store_true", help="Refresh just this file in the ledger")
    decision_parser.set_defaults(function=command_record_decision)

    watch_parser = subparsers.add_parser(
        "watch",
        help="Watch a registered folder; do not scan a user profile",
    )
    _add_discovery(watch_parser)
    _add_common_limits(watch_parser)
    watch_parser.add_argument(
        "--path",
        help="Already-registered folder to watch; skip discovery when set",
    )
    watch_parser.add_argument("--agent", default="observer")
    watch_parser.add_argument("--interval", type=float, default=10.0)
    watch_parser.add_argument("--discover-every", type=int, default=30)
    watch_parser.add_argument("--once", action="store_true", help="Run a single poll and exit")
    watch_parser.set_defaults(function=command_watch)

    stats_parser = subparsers.add_parser("stats", help="Show graph and corpus counts")
    stats_parser.set_defaults(function=command_stats)

    explain_parser = subparsers.add_parser("explain-project", help="Explain canonical project matching")
    explain_parser.add_argument("--path")
    _add_allow_broad(explain_parser)
    explain_parser.set_defaults(function=command_explain_project)

    validate_parser = subparsers.add_parser("validate", help="Validate graph and evidence invariants")
    validate_parser.add_argument("--project-id")
    validate_parser.set_defaults(function=command_validate)

    record_validation_parser = subparsers.add_parser(
        "record-validation", help="Record a named validation for a claim"
    )
    record_validation_parser.add_argument(
        "claim_id", nargs="?", help="Claim id or a unique 8+ character prefix (or use --text)"
    )
    record_validation_parser.add_argument("--text", help="Exact claim text, looked up in --path's project")
    record_validation_parser.add_argument("--path", help="Project folder for --text lookup")
    record_validation_parser.add_argument("--project-id", help="Project id for --text lookup")
    record_validation_parser.add_argument("--agent", help="Who is recording this (attribution)")
    record_validation_parser.add_argument("--evidence", help="Short evidence note, stored in details.evidence")
    record_validation_parser.add_argument("--validator", required=True)
    record_validation_parser.add_argument("--result", choices=sorted(VALIDATION_RESULTS), required=True)
    record_validation_parser.add_argument("--details", help="Validation details as a JSON object")
    record_validation_parser.add_argument("--details-file", help="Path to validation details JSON")
    record_validation_parser.set_defaults(function=command_record_validation)

    cleanup_parser = subparsers.add_parser(
        "cleanup-projects",
        help="Report duplicate and junk project registrations (dry run unless --apply --yes)",
    )
    cleanup_parser.add_argument("--apply", action="store_true", help="Change the ledger (needs --yes)")
    cleanup_parser.add_argument("--yes", action="store_true", help="Confirm --apply after a backup")
    cleanup_parser.add_argument("--only", choices=["merge", "prune"], help="Apply only merges or only prunes")
    cleanup_parser.add_argument(
        "--include-protected", action="store_true", help="Also prune projects with proposed/validated claims"
    )
    cleanup_parser.add_argument(
        "--project-id", action="append", help="Limit --apply to these project ids (repeatable)"
    )
    cleanup_parser.add_argument(
        "--batch-rows",
        type=int,
        default=2000,
        help="Rows deleted per write transaction during --apply (default 2000)",
    )
    cleanup_parser.add_argument(
        "--pause-ms",
        type=int,
        default=50,
        help="Pause between write transactions so other tools get the lock (default 50)",
    )
    cleanup_parser.set_defaults(function=command_cleanup_projects)

    prune_parser = subparsers.add_parser(
        "prune-orphans",
        help="Remove chunks of superseded file versions (dry run unless --apply --yes)",
    )
    prune_parser.add_argument("--apply", action="store_true", help="Change the ledger (needs --yes)")
    prune_parser.add_argument("--yes", action="store_true", help="Confirm --apply after a backup")
    prune_parser.add_argument("--batch-rows", type=int, default=2000)
    prune_parser.add_argument("--pause-ms", type=int, default=50)
    prune_parser.set_defaults(function=command_prune_orphans)

    compact_parser = subparsers.add_parser(
        "compact",
        help="Reclaim free space with VACUUM (dry run by default; locks the ledger while it runs)",
    )
    compact_parser.add_argument("--yes", action="store_true", help="Run VACUUM now (exclusive lock)")
    compact_parser.set_defaults(function=command_compact)
    usage_parser = subparsers.add_parser("usage", help="Run counts by agent and project")
    usage_parser.add_argument("--since", help="ISO timestamp lower bound, e.g. 2026-10-01")
    usage_parser.set_defaults(function=command_usage)

    audit_parser = subparsers.add_parser("audit", help="Run a lightweight Match Move coverage audit")
    audit_parser.add_argument("request")
    audit_parser.add_argument("--answer")
    audit_parser.add_argument("--answer-file")
    audit_parser.add_argument("--path")
    audit_parser.add_argument("--project-id")
    audit_parser.add_argument("--agent", default="unknown")
    audit_parser.add_argument("--token-budget", type=int, default=Limits.query_token_budget)
    audit_parser.set_defaults(function=command_audit)

    check_parser = subparsers.add_parser(
        "check", help="Answer typed claim/choice/value questions from ledger evidence (rso-check/v1)"
    )
    check_parser.add_argument("--questions", required=True, help="JSON file of questions, or - for stdin")
    check_parser.add_argument("--path")
    check_parser.add_argument("--project-id")
    check_parser.add_argument("--agent", default="unknown")
    check_parser.add_argument("--limit", type=int, default=Limits.check_limit)
    check_parser.add_argument(
        "--byte-budget",
        type=int,
        dest="byte_budget",
        help="Trim the result to this many ASCII JSON bytes (default: untrimmed)",
    )
    check_parser.set_defaults(function=command_check)

    packet_parser = subparsers.add_parser("explain", help="Explain a saved context packet or check")
    packet_parser.add_argument("packet_hash")
    packet_parser.set_defaults(function=command_explain)

    compact_parser = subparsers.add_parser(
        "compact-pointers",
        help="Clear stored chunk bodies that can be reconstructed from live files",
    )
    compact_parser.set_defaults(function=command_compact_pointers)

    admin_parser = subparsers.add_parser(
        "admin",
        help="HTML viewer bound to 127.0.0.1, with a CSRF-protected validation triage page at /triage",
    )
    admin_parser.add_argument("--port", type=int, default=7432)
    admin_parser.add_argument("--validator", help="Default validator name on the triage page (or RSO_VALIDATOR)")
    admin_parser.set_defaults(function=command_admin)

    replay_parser = subparsers.add_parser(
        "replay",
        help="Re-run recorded runs against the current build and report packet drift",
    )
    replay_parser.add_argument("--path", default=None)
    replay_parser.add_argument("--project-id", default=None)
    replay_parser.add_argument("--agent", default="replay")
    replay_parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Replay only the newest N recorded runs",
    )
    replay_parser.add_argument(
        "--include-historical",
        action="store_true",
        help="Also replay runs recorded at an older corpus version",
    )
    replay_parser.set_defaults(function=command_replay)

    doctor_parser = subparsers.add_parser("doctor", help="Check local runtime support")
    doctor_parser.add_argument(
        "--integrity", action="store_true", help="Also run PRAGMA quick_check (slow on large ledgers)"
    )
    doctor_parser.set_defaults(function=command_doctor)

    mcp_parser = subparsers.add_parser(
        "mcp",
        help="Serve a local stdio MCP adapter bound to --root folders",
    )
    mcp_parser.add_argument(
        "--db",
        default=argparse.SUPPRESS,
        help="SQLite database path (also accepted after mcp for host configs)",
    )
    mcp_parser.add_argument(
        "--root",
        action="append",
        dest="roots",
        help=(
            "Launch root (repeatable). Optional: without it the host's working directory "
            "is used when bounded, and tool calls may name any bounded project folder."
        ),
    )
    mcp_parser.add_argument(
        "--strict-roots",
        action="store_true",
        help="Serve only folders under --root (or the working directory); refuse any other path",
    )
    mcp_parser.add_argument(
        "--install-runtime",
        action="store_true",
        help="Create or refresh the isolated MCP SDK venv and exit",
    )
    mcp_parser.add_argument(
        "--status",
        action="store_true",
        help="Print isolated runtime and SDK status as JSON and exit",
    )
    mcp_parser.add_argument(
        "--setup",
        action="store_true",
        help="Write an RSO-owned MCP entry for --client. No --root is pinned unless given.",
    )
    mcp_parser.add_argument(
        "--remove",
        action="store_true",
        help="Remove only the RSO-owned rso-context MCP entry for --client",
    )
    mcp_parser.add_argument(
        "--client",
        choices=(*MCP_SETUP_CLIENTS, "all"),
        help="Host to configure, or all of them: " + ", ".join(MCP_SETUP_CLIENTS),
    )
    mcp_parser.add_argument(
        "--config",
        help="Client config path. Tests and isolated checks must pass this; omit to use the host default.",
    )
    mcp_parser.set_defaults(function=command_mcp)
    return parser


def main(argv: list[str] | None = None) -> int:
    # CLI JSON is UTF-8 even when Windows redirects output through a legacy
    # code page. Leave in-memory streams used by embedding callers alone.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.function(args))
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        print(
            json.dumps(
                {"error": type(error).__name__, "message": str(error)},
                ensure_ascii=True,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2
