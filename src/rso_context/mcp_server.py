"""MCP stdio adapter. Imported only when the isolated SDK runtime is present."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3

from . import __version__
from .db import Database, SchemaVersionError
from .ingest import use_workspace
from .mcp_contract import (
    ACCESS_OPEN,
    ACCESS_STRICT,
    PROTOCOL_ID,
    TOOL_NAMES,
    alias_is_visible,
    bind_roots,
    require_agent,
    resolve_workspace_path,
    restrict_packet_to_roots,
)
from .audit import propose_claim, record_validation, resolve_claim_id
from .check import CHECK_SCHEMA, check_questions, explain_check, fit_check
from .compact import compact_packet, expand_reference
from .config import Limits
from .query import query_context
from .resume import resume_context

try:  # the SDK runtime brings pydantic; elsewhere the aliases fall back to plain int
    from typing import Annotated

    from pydantic import Field

    ByteBudget = Annotated[int, Field(ge=512, le=65536, description="Wire byte budget, 512 to 65536.")]
    QueryLimit = Annotated[int, Field(ge=1, le=50, description="Evidence items, 1 to 50.")]
    TokenBudget = Annotated[int, Field(ge=1, le=200000, description="Token budget, 1 to 200000.")]
except ImportError:  # pragma: no cover
    ByteBudget = QueryLimit = TokenBudget = int


INSTRUCTIONS = (
    "Local RSO Context evidence ledger over bounded folders. "
    "Pass the absolute path of the project folder you are working in as path. "
    "rso_query works on any ingested folder; rso_use is optional and only needed "
    "for a folder that has never been ingested or to refresh changed files. "
    "path must be a bounded project folder, never a user profile, Documents, "
    "Downloads, a drive root, or a system folder; under --strict-roots it must "
    "also sit under a launch --root. "
    "Tools do not accept a database path. "
    "agent is attribution, not authority; use your own agent name. "
    "rso_use and rso_query write to the ledger. "
    "rso_query returns a compact packet; rso_expand recovers omitted evidence. "
    "rso_check answers typed questions with evidence statuses, not probabilities; it also writes. "
    "Do not treat symbolic checks as named verification. "
    "rso_validate records a named validation (validator + result) for one claim; it writes."
)


def _tool_error():
    try:
        from mcp.server.mcpserver.exceptions import ToolError
        return ToolError
    except ImportError:
        return ValueError


def _database(db_path: str) -> Database:
    database = Database(db_path)
    database.initialize()
    return database


def _raise_tool(error_type, error) -> None:
    raise error_type(str(error).strip() or type(error).__name__) from error


def _invoke(error_type, fn):
    try:
        return fn()
    except error_type:
        raise
    except (ValueError, OSError, KeyError, TypeError, SchemaVersionError, sqlite3.Error, RuntimeError) as error:
        _raise_tool(error_type, error)
    except Exception as error:  # noqa: BLE001 - an agent must see why, not a generic failure
        raise error_type(f"{type(error).__name__}: {error}") from error


def _payload_json(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def call_tool_result(payload: dict):
    """Text-only tool result. Avoids duplicating the packet in structuredContent."""
    from mcp_types import CallToolResult, TextContent

    return CallToolResult(content=[TextContent(type="text", text=_payload_json(payload))])


def tool_result_wire_bytes(payload: dict) -> int:
    """JSON-RPC tools/call result size for a text-only CallToolResult."""
    result = call_tool_result(payload)
    dumped = json.loads(result.model_dump_json(by_alias=True, exclude_none=True))
    message = {"jsonrpc": "2.0", "id": 1, "result": dumped}
    return len(json.dumps(message, ensure_ascii=True, separators=(",", ":")).encode("utf-8"))


def fit_to_wire_budget(build, byte_budget: int) -> dict:
    """Largest build(inner) whose MCP wire result fits byte_budget.

    The wire result is larger than the packet's own byte count because JSON
    escaping inflates the text, and packet size moves in whole evidence spans,
    so the inner budget is found by binary search. Stepping down by the
    overshoot stalled on a packet a few bytes over and fell back to an empty
    256-byte packet, which agents read as RSO finding nothing.
    """
    budget = max(256, int(byte_budget))
    payload = build(budget)
    if tool_result_wire_bytes(payload) <= budget:
        return payload
    low, high = 256, budget - 1
    best = None
    while low <= high:
        inner = (low + high) // 2
        candidate = build(inner)
        if tool_result_wire_bytes(candidate) <= budget:
            best = candidate
            low = inner + 1
        else:
            high = inner - 1
    return best if best is not None else build(256)


def fit_payload_to_wire_budget(source: dict, *, byte_budget: int, compact: bool = True) -> dict:
    """Shrink a compact packet until the MCP wire result is within byte_budget."""
    if not compact:
        payload = dict(source)
        if tool_result_wire_bytes(payload) <= max(256, int(byte_budget)):
            return payload
    return fit_to_wire_budget(lambda inner: compact_packet(source, byte_budget=inner), byte_budget)


def project_ids_visible_to_roots(database: Database, roots: list[Path]) -> set[str]:
    """Projects with at least one alias path under a launch root."""
    with database.connect() as connection:
        rows = connection.execute(
            "SELECT project_id, resolved_path FROM project_aliases "
            "WHERE resolved_path IS NOT NULL"
        ).fetchall()
    visible: set[str] = set()
    for row in rows:
        if alias_is_visible(row["resolved_path"], roots):
            visible.add(str(row["project_id"]))
    return visible


def bound_packet(database: Database, packet: dict, roots: list[Path]) -> dict:
    """MCP responses may only cite sources under launch roots."""
    return restrict_packet_to_roots(packet, roots, project_ids_visible_to_roots(database, roots))


def explain_packet(database: Database, packet_hash: str, roots: list[Path]) -> dict:
    """Return a saved run packet only when its project alias sits under a launch root."""
    digest = str(packet_hash or "").strip()
    if not digest:
        raise ValueError("packet_hash is required")
    with database.connect() as connection:
        row = connection.execute(
            "SELECT id,project_id,query_text,corpus_version,config_json,packet_json,packet_hash,"
            "elapsed_ms,created_at FROM runs WHERE packet_hash=? ORDER BY created_at DESC LIMIT 1",
            (digest,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Unknown packet hash: {digest}")
        aliases = connection.execute(
            "SELECT resolved_path FROM project_aliases "
            "WHERE project_id=? AND resolved_path IS NOT NULL",
            (row["project_id"],),
        ).fetchall()
    if not any(alias_is_visible(item["resolved_path"], roots) for item in aliases):
        raise ValueError("packet is outside the server's allowed roots")
    result = dict(row)
    result["config"] = json.loads(result.pop("config_json"))
    packet = json.loads(result.pop("packet_json"))
    if packet.get("schema") == CHECK_SCHEMA:
        with database.connect() as connection:
            result["packet"] = explain_check(connection, packet, project_ids_visible_to_roots(database, roots))
    else:
        result["packet"] = bound_packet(database, packet, roots)
    return result


def build_server(*, db_path: str, roots: list[str], strict_roots: bool = False):
    """Build the stdio MCP server bound to one database.

    Launch roots are always served. Unless strict_roots is set, a tool call may
    also name any other bounded project folder; each folder used that way is
    remembered for this server process so explain and expand can reach its
    packets and evidence.
    """
    from mcp.server import MCPServer

    error_type = _tool_error()
    access = ACCESS_STRICT if strict_roots else ACCESS_OPEN
    allowed = bind_roots(roots, allow_network=True) if roots else []
    granted: list[Path] = []
    database = _database(db_path)
    ledger = Path(db_path).expanduser().resolve()

    mcp = MCPServer(
        "rso-context",
        version=__version__,
        description="Local evidence ledger over bounded project folders",
        instructions=INSTRUCTIONS,
    )

    def workspace(path: str) -> str:
        if access == ACCESS_STRICT and not allowed:
            raise ValueError(
                "This server runs with --strict-roots and has no launch root. "
                "Its host must start it with --root <project> or from the project folder."
            )
        resolved = resolve_workspace_path(path, allowed, database_path=ledger, access=access)
        if not any(alias_is_visible(resolved, [root]) for root in allowed + granted):
            granted.append(resolved)
        return str(resolved)

    def visible() -> list[Path]:
        return allowed + granted

    @mcp.tool()
    def rso_use(path: str, agent: str) -> dict:
        """First-time ingest, or a cheap freshness check plus small refresh, then a resume packet."""

        def run():
            resolved = workspace(path)
            attributed = require_agent(agent)
            ingest = use_workspace(database, resolved, agent=attributed)
            packet = resume_context(database, path=resolved, agent=attributed)
            return {"schema": "rso-context-use/v1", "ingest": ingest, "resume": packet}

        return _invoke(error_type, run)

    @mcp.tool(structured_output=False)
    def rso_query(
        query: str,
        path: str,
        agent: str,
        limit: QueryLimit = Limits.query_limit,
        token_budget: TokenBudget = Limits.query_token_budget,
        compact: bool = True,
        byte_budget: ByteBudget = Limits.compact_byte_budget,
    ):
        """Return a compact evidence packet by default. This writes a run record and consumes budget."""

        def run():
            resolved = workspace(path)
            attributed = require_agent(agent)
            if not str(query).strip():
                raise ValueError("query is required")
            packet = bound_packet(
                database,
                query_context(
                    database,
                    query,
                    path=resolved,
                    agent=attributed,
                    limit=limit,
                    token_budget=token_budget,
                ),
                visible(),
            )
            fitted = fit_payload_to_wire_budget(packet, byte_budget=byte_budget, compact=compact)
            return call_tool_result(fitted)

        return _invoke(error_type, run)

    @mcp.tool(structured_output=False)
    def rso_check(
        questions: list[dict],
        path: str,
        agent: str,
        byte_budget: ByteBudget = Limits.compact_byte_budget,
    ):
        """Answer typed claim/choice/value questions from ledger evidence. Writes a run record."""

        def run():
            resolved = workspace(path)
            attributed = require_agent(agent)
            full = check_questions(database, questions, path=resolved, agent=attributed, roots=visible())
            return call_tool_result(fit_to_wire_budget(lambda inner: fit_check(full, inner), byte_budget))

        return _invoke(error_type, run)

    @mcp.tool()
    def rso_resume(path: str, agent: str, limit: QueryLimit = 8) -> dict:
        """Return a compact resume packet. Does not ingest."""

        def run():
            resolved = workspace(path)
            attributed = require_agent(agent)
            return resume_context(database, path=resolved, agent=attributed, limit=limit)

        return _invoke(error_type, run)

    @mcp.tool()
    def rso_explain(packet_hash: str) -> dict:
        """Return a saved query packet from the launch-bound ledger if its project is in-root."""
        return _invoke(error_type, lambda: explain_packet(database, packet_hash, visible()))

    @mcp.tool(structured_output=False)
    def rso_expand(ref: str, max_bytes: ByteBudget = Limits.compact_byte_budget):
        """Retrieve omitted evidence by expansion reference. Bounded; stale if the file changed."""

        def run():
            if not str(ref).strip():
                raise ValueError("ref is required")
            roots = visible()
            return call_tool_result(
                fit_to_wire_budget(
                    lambda inner: expand_reference(database, ref, roots=roots, max_bytes=inner),
                    max_bytes,
                )
            )

        return _invoke(error_type, run)

    @mcp.tool()
    def rso_validate(
        claim: str,
        validator: str,
        result: str,
        agent: str,
        path: str = "",
        details: dict | None = None,
        evidence: str = "",
    ) -> dict:
        """Record a named validation for a claim. This writes."""

        def run():
            attributed = require_agent(agent)
            if not str(validator or "").strip():
                raise ValueError("validator must name the person or deterministic check that decided")
            payload = dict(details or {})
            if not str(payload.get("evidence") or "").strip():
                payload.pop("evidence", None)
                if str(evidence or "").strip():
                    payload["evidence"] = str(evidence).strip()
            if not (str(payload.get("evidence") or "").strip() or str(payload.get("command") or "").strip()):
                raise ValueError(
                    "evidence is required: say what was read or run (the evidence argument, "
                    "or details.evidence or details.command)"
                )
            resolved = workspace(path) if str(path or "").strip() else None
            looks_like_id = bool(re.fullmatch(r"[0-9a-fA-F-]{8,}", str(claim or "").strip()))
            if not looks_like_id and resolved is None:
                raise ValueError("path is required to look a claim up by its text")
            hidden = "Claim is not in a project visible to this server"
            try:
                claim_id = resolve_claim_id(
                    database,
                    str(claim) if looks_like_id else None,
                    text=None if looks_like_id else str(claim),
                    path=resolved,
                )
            except ValueError:
                if looks_like_id:
                    raise ValueError(hidden) from None
                raise
            visible_ids = project_ids_visible_to_roots(database, visible())
            with database.connect() as connection:
                row = connection.execute("SELECT project_id FROM claims WHERE id=?", (claim_id,)).fetchone()
            if row is None or str(row["project_id"]) not in visible_ids:
                raise ValueError(hidden)
            return record_validation(
                database,
                claim_id,
                validator=validator,
                result=result,
                details=payload,
                agent=attributed,
            )

        return _invoke(error_type, run)

    @mcp.tool()
    def rso_propose(text: str, path: str, agent: str) -> dict:
        """File a proposed claim for a registered project. It stays proposed until a named validation."""

        def run():
            resolved = workspace(path)
            attributed = require_agent(agent)
            return propose_claim(database, text, agent=attributed, path=resolved)

        return _invoke(error_type, run)

    advertised = {
        rso_propose.__name__,
        rso_validate.__name__,
        rso_use.__name__,
        rso_query.__name__,
        rso_check.__name__,
        rso_resume.__name__,
        rso_explain.__name__,
        rso_expand.__name__,
    }
    if advertised != set(TOOL_NAMES):
        raise RuntimeError(f"MCP tool names drifted from contract: {sorted(advertised)}")
    mcp._rso_meta = {  # type: ignore[attr-defined]
        "protocol_id": PROTOCOL_ID,
        "version": __version__,
        "db": str(Path(db_path)),
        "roots": [str(path) for path in allowed],
        "access": access,
    }
    return mcp


def serve_stdio(*, db_path: str, roots: list[str], strict_roots: bool = False) -> None:
    """Block on stdin/stdout. stdout is the MCP wire."""
    build_server(db_path=db_path, roots=roots, strict_roots=strict_roots).run()
