from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from .config import is_sensitive_path
from .db import Database, json_text
from .identity import resolve_existing_project, utc_now
from .ingest import CLAIM_NAMESPACE, _canonical_name, contains_sensitive_content
from .query import _tokens, query_context


VALIDATION_RESULTS = {"verified", "disputed", "superseded"}


def validator_is_agent(validator: str, agent: str | None) -> bool:
    """True when the validator is the recording agent or a look-alike of its name."""

    def key(text: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFKC", str(text)).casefold() if c.isalnum())

    agent_key = key(agent or "")
    if not agent_key:
        return False
    validator_key = key(validator)
    return validator_key == agent_key or (len(agent_key) >= 3 and agent_key in validator_key)


def record_validation(
    database: Database,
    claim_id: str,
    *,
    validator: str,
    result: str,
    details: dict[str, object] | None = None,
    agent: str | None = None,
) -> dict[str, object]:
    """Record a named validation. Only this changes a claim's trust_state.

    ``validator`` names who or what checked the claim (a person, a test suite, a
    command). ``agent`` is attribution for whoever recorded it.
    """
    database.initialize()
    validator_name = validator.strip()
    validation_result = result.strip().casefold()
    if not validator_name:
        raise ValueError("Validator name is required")
    if validation_result not in VALIDATION_RESULTS:
        allowed = ", ".join(sorted(VALIDATION_RESULTS))
        raise ValueError(f"Validation result must be one of: {allowed}")
    if validator_is_agent(validator_name, agent):
        raise ValueError("validator must name the person or deterministic check that decided, not the calling agent")
    if details is not None and not isinstance(details, dict):
        raise ValueError("Validation details must be a JSON object")
    details = dict(details or {})
    if agent and str(agent).strip():
        details["recorded_by"] = str(agent).strip()

    now = utc_now()
    with database.transaction() as connection:
        claim = connection.execute(
            "SELECT id,project_id,display_text,trust_state FROM claims WHERE id=?", (claim_id,)
        ).fetchone()
        if claim is None:
            raise ValueError(f"Unknown claim id: {claim_id}")
        cursor = connection.execute(
            "INSERT INTO validations(claim_id,validator,result,details_json,observed_at) "
            "VALUES(?,?,?,?,?)",
            (claim_id, validator_name, validation_result, json_text(details or {}), now),
        )
        connection.execute(
            "UPDATE claims SET trust_state=?,updated_at=? WHERE id=?",
            (validation_result, now, claim_id),
        )
        connection.execute(
            "UPDATE projects SET corpus_version=corpus_version+1,updated_at=? WHERE id=?",
            (now, claim["project_id"]),
        )
        connection.execute("DELETE FROM cache WHERE project_id=?", (claim["project_id"],))
        validation = dict(
            connection.execute(
                "SELECT id,claim_id,validator,result,details_json,observed_at "
                "FROM validations WHERE id=?",
                (cursor.lastrowid,),
            ).fetchone()
        )
        updated_claim = dict(
            connection.execute(
                "SELECT id,project_id,display_text,trust_state,created_by FROM claims WHERE id=?",
                (claim_id,),
            ).fetchone()
        )

    validation["details"] = json.loads(validation.pop("details_json"))
    return {
        "schema": "rso-claim-validation/v1",
        "claim": updated_claim,
        "validation": validation,
    }


def resolve_claim_id(
    database: Database,
    claim: str | None = None,
    *,
    text: str | None = None,
    path: str | Path | None = None,
    project_id: str | None = None,
) -> str:
    """Find one claim by full id, unique id prefix (8+ chars), or exact claim text.

    Text lookup uses the same normalization as ingest and propose, inside the
    project at ``path`` / ``project_id``. Ambiguity is an error, never a guess.
    """
    database.initialize()
    value = str(claim or "").strip()
    with database.connect() as connection:
        if value:
            row = connection.execute("SELECT id FROM claims WHERE id=?", (value,)).fetchone()
            if row is not None:
                return str(row["id"])
            if len(value) >= 8 and re.fullmatch(r"[0-9a-fA-F-]+", value):
                rows = connection.execute(
                    "SELECT id FROM claims WHERE id >= ? AND id < ? LIMIT 2",
                    (value.casefold(), value.casefold() + "\uffff"),
                ).fetchall()
                if len(rows) == 1:
                    return str(rows[0]["id"])
                if len(rows) > 1:
                    raise ValueError(f"Claim id prefix is ambiguous: {value}")
            if text is None:
                raise ValueError(f"Unknown claim id: {value}")
        if not text or not str(text).strip():
            raise ValueError("Provide a claim id or --text with the claim's exact text")
    project = resolve_existing_project(database, path=path, project_id=project_id)
    normalized = _canonical_name(re.sub(r"\s+", " ", str(text)).strip())
    with database.connect() as connection:
        row = connection.execute(
            "SELECT id FROM claims WHERE project_id=? AND normalized_text=?",
            (str(project["id"]), normalized),
        ).fetchone()
    if row is None:
        raise ValueError(
            "No claim with that text in this project. File it with `rso-context propose` "
            "first, then record the validation against the returned id."
        )
    return str(row["id"])


def propose_claim(
    database: Database,
    text: str,
    *,
    agent: str,
    path: str | Path | None = None,
    project_id: str | None = None,
) -> dict[str, object]:
    import uuid

    database.initialize()
    agent_name = agent.strip()
    if not agent_name:
        raise ValueError("Agent name is required")
    display = re.sub(r"\s+", " ", text).strip()
    if not display:
        raise ValueError("Claim text is required")
    normalized = _canonical_name(display)
    project = resolve_existing_project(database, path=path, project_id=project_id)
    project_id_value = str(project["id"])
    claim_id = str(uuid.uuid5(CLAIM_NAMESPACE, f"{project_id_value}:{normalized}"))
    now = utc_now()
    with database.transaction() as connection:
        existing = connection.execute(
            "SELECT id,project_id,display_text,trust_state,created_by,created_at,updated_at "
            "FROM claims WHERE project_id=? AND normalized_text=?",
            (project_id_value, normalized),
        ).fetchone()
        if existing is not None:
            claim = dict(existing)
            already_existed = True
        else:
            connection.execute(
                "INSERT INTO claims(id,project_id,normalized_text,display_text,trust_state,created_by,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (
                    claim_id,
                    project_id_value,
                    normalized,
                    display,
                    "proposed",
                    agent_name,
                    now,
                    now,
                ),
            )
            connection.execute("DELETE FROM cache WHERE project_id=?", (project_id_value,))
            claim = dict(
                connection.execute(
                    "SELECT id,project_id,display_text,trust_state,created_by,created_at,updated_at "
                    "FROM claims WHERE id=?",
                    (claim_id,),
                ).fetchone()
            )
            already_existed = False
    return {
        "schema": "rso-claim-proposal/v1",
        "claim": claim,
        "already_existed": already_existed,
    }


def pending_validations(
    database: Database,
    *,
    agent: str | None = None,
    path: str | Path | None = None,
    project_id: str | None = None,
    all_projects: bool = False,
) -> dict[str, object]:
    del agent
    database.initialize()
    if all_projects and path is None and project_id is None:
        return _pending_all_projects(database)
    project = resolve_existing_project(database, path=path, project_id=project_id)
    project_id_value = str(project["id"])
    with database.connect() as connection:
        rows = connection.execute(
            """
            SELECT c.id, c.display_text, c.trust_state, c.created_by, c.updated_at
            FROM claims c
            WHERE c.project_id=?
              AND (
                c.trust_state='proposed'
                OR (
                  c.trust_state='observed'
                  AND NOT EXISTS (SELECT 1 FROM validations v WHERE v.claim_id=c.id)
                )
              )
            ORDER BY c.updated_at DESC, c.id DESC
            LIMIT 20
            """,
            (project_id_value,),
        ).fetchall()
    return {
        "schema": "rso-pending-validations/v1",
        "project_id": project_id_value,
        "claims": [dict(row) for row in rows],
    }


def _pending_all_projects(database: Database, per_project: int = 20) -> dict[str, object]:
    with database.connect() as connection:
        projects = connection.execute(
            "SELECT id, display_name FROM projects ORDER BY display_name, id"
        ).fetchall()
        summaries = []
        total_proposed = 0
        total_unvalidated = 0
        for project in projects:
            pid = str(project["id"])
            counts = connection.execute(
                """
                SELECT
                  SUM(CASE WHEN c.trust_state='proposed' THEN 1 ELSE 0 END) AS proposed,
                  SUM(CASE WHEN c.trust_state='observed' AND NOT EXISTS
                    (SELECT 1 FROM validations v WHERE v.claim_id=c.id) THEN 1 ELSE 0 END) AS unvalidated
                FROM claims c WHERE c.project_id=?
                """,
                (pid,),
            ).fetchone()
            proposed = int(counts["proposed"] or 0)
            unvalidated = int(counts["unvalidated"] or 0)
            if not proposed:
                continue
            rows = connection.execute(
                "SELECT c.id, c.display_text, c.trust_state, c.created_by, c.updated_at FROM claims c "
                "WHERE c.project_id=? AND c.trust_state='proposed' ORDER BY c.updated_at DESC, c.id DESC LIMIT ?",
                (pid, per_project),
            ).fetchall()
            total_proposed += proposed
            total_unvalidated += unvalidated
            summaries.append({
                "project_id": pid,
                "project_name": project["display_name"],
                "proposed": proposed,
                "unvalidated_observed": unvalidated,
                "claims": [dict(row) for row in rows],
            })
    return {
        "schema": "rso-pending-validations/v1",
        "scope": "all_projects",
        "projects": summaries,
        "totals": {"proposed": total_proposed, "projects_with_proposed": len(summaries)},
        "note": "Proposed claims wait for a named validation. Pass --path to list one project, including unvalidated observed claims.",
    }


def agent_inbox(
    database: Database,
    *,
    path: str | Path | None = None,
    project_id: str | None = None,
    topic: str | None = None,
    limit: int = 50,
    all_projects: bool = False,
) -> dict[str, object]:
    """Return open RSO coordination cards without unrelated pending claims."""
    database.initialize()
    if limit < 1 or limit > 200:
        raise ValueError("limit must be between 1 and 200")
    topic_value = topic.strip().casefold() if topic else None
    if topic_value and not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", topic_value):
        raise ValueError("topic must be a stable lowercase slug")
    if all_projects and path is None and project_id is None:
        parameters: list[object] = []
        topic_sql = ""
        if topic_value:
            topic_sql = " AND c.display_text LIKE ?"
            parameters.append(f"%| topic={topic_value} |%")
        parameters.append(limit)
        with database.connect() as connection:
            rows = connection.execute(
                "SELECT c.id,c.project_id,p.display_name AS project_name,c.display_text,c.created_by,c.updated_at "
                "FROM claims c JOIN projects p ON p.id=c.project_id WHERE c.trust_state='proposed' "
                "AND c.display_text LIKE 'RSO-CARD/v1 |%'"
                f"{topic_sql} ORDER BY c.updated_at DESC,c.id DESC LIMIT ?",
                tuple(parameters),
            ).fetchall()
        return {
            "schema": "rso-agent-inbox/v1",
            "scope": "all_projects",
            "project_id": None,
            "topic": topic_value,
            "cards": [dict(row) for row in rows],
        }
    project = resolve_existing_project(database, path=path, project_id=project_id)
    project_id_value = str(project["id"])
    parameters: list[object] = [project_id_value]
    topic_sql = ""
    if topic_value:
        topic_sql = " AND c.display_text LIKE ?"
        parameters.append(f"%| topic={topic_value} |%")
    parameters.append(limit)
    with database.connect() as connection:
        rows = connection.execute(
            "SELECT c.id,c.display_text,c.created_by,c.updated_at "
            "FROM claims c WHERE c.project_id=? AND c.trust_state='proposed' "
            "AND c.display_text LIKE 'RSO-CARD/v1 |%'"
            f"{topic_sql} ORDER BY c.updated_at DESC,c.id DESC LIMIT ?",
            tuple(parameters),
        ).fetchall()
    return {
        "schema": "rso-agent-inbox/v1",
        "project_id": project_id_value,
        "topic": topic_value,
        "cards": [dict(row) for row in rows],
    }


def validate_graph(database: Database, project_id: str | None = None) -> dict[str, object]:
    database.initialize()
    project_filter = " AND p.id=?" if project_id else ""
    parameters = (project_id,) if project_id else ()
    with database.connect() as connection:
        quick_check = connection.execute("PRAGMA quick_check").fetchone()[0]
        missing_current_versions = connection.execute(
            "SELECT COUNT(*) FROM sources s JOIN projects p ON p.id=s.project_id "
            "LEFT JOIN source_versions v ON v.source_id=s.id AND v.content_hash=s.current_hash "
            f"WHERE s.active=1 AND v.id IS NULL{project_filter}",
            parameters,
        ).fetchone()[0]
        claims_without_evidence = connection.execute(
            "SELECT COUNT(*) FROM claims c JOIN projects p ON p.id=c.project_id "
            "LEFT JOIN claim_evidence e ON e.claim_id=c.id "
            f"WHERE c.trust_state IN ('observed','verified') AND e.claim_id IS NULL{project_filter}",
            parameters,
        ).fetchone()[0]
        dangling_edges = connection.execute(
            "SELECT COUNT(*) FROM edges e JOIN projects p ON p.id=e.project_id "
            "LEFT JOIN nodes s ON s.id=e.subject_id LEFT JOIN nodes o ON o.id=e.object_id "
            f"WHERE (s.id IS NULL OR o.id IS NULL){project_filter}",
            parameters,
        ).fetchone()[0]
        current_chunks = connection.execute(
            "SELECT COUNT(*) FROM chunks c JOIN source_versions v ON v.id=c.source_version_id "
            "JOIN sources s ON s.id=v.source_id JOIN projects p ON p.id=s.project_id "
            f"WHERE s.active=1 AND s.current_hash=v.content_hash{project_filter}",
            parameters,
        ).fetchone()[0]
        validation_state_mismatches = connection.execute(
            "SELECT COUNT(*) FROM claims c JOIN projects p ON p.id=c.project_id "
            "JOIN validations v ON v.id=(SELECT MAX(v2.id) FROM validations v2 "
            "WHERE v2.claim_id=c.id) "
            f"WHERE c.trust_state<>v.result{project_filter}",
            parameters,
        ).fetchone()[0]
        sensitive_active_sources = sum(
            1
            for row in connection.execute(
                "SELECT s.resolved_path FROM sources s JOIN projects p ON p.id=s.project_id "
                f"WHERE s.active=1{project_filter}",
                parameters,
            )
            if is_sensitive_path(Path(row["resolved_path"]))
        )
        sensitive_current_chunks = sum(
            1
            for row in connection.execute(
                "SELECT c.text FROM chunks c JOIN source_versions v ON v.id=c.source_version_id "
                "JOIN sources s ON s.id=v.source_id JOIN projects p ON p.id=s.project_id "
                f"WHERE s.active=1 AND s.current_hash=v.content_hash{project_filter}",
                parameters,
            )
            if contains_sensitive_content(str(row["text"]))
        )

    checks = {
        "sqlite_quick_check": quick_check,
        "missing_current_versions": int(missing_current_versions),
        "claims_without_evidence": int(claims_without_evidence),
        "dangling_edges": int(dangling_edges),
        "current_chunks": int(current_chunks),
        "validation_state_mismatches": int(validation_state_mismatches),
        "sensitive_active_sources": int(sensitive_active_sources),
        "sensitive_current_chunks": int(sensitive_current_chunks),
    }
    passed = (
        quick_check == "ok"
        and missing_current_versions == 0
        and claims_without_evidence == 0
        and dangling_edges == 0
        and validation_state_mismatches == 0
        and sensitive_active_sources == 0
        and sensitive_current_chunks == 0
    )
    return {
        "schema": "rso-graph-validation/v1",
        "project_id": project_id,
        "result": "pass" if passed else "fail",
        "checks": checks,
    }


def _answer_statements(answer: str) -> list[str]:
    candidates = re.split(r"(?<=[.!?])\s+|\n+", answer)
    return [re.sub(r"\s+", " ", value).strip(" -*\t") for value in candidates if len(value.strip()) >= 12]


def audit_answer(
    database: Database,
    request: str,
    answer: str,
    *,
    path: str | Path | None = None,
    project_id: str | None = None,
    agent: str = "unknown",
    token_budget: int = 4_000,
) -> dict[str, object]:
    packet = query_context(
        database,
        request,
        path=path,
        project_id=project_id,
        agent=agent,
        token_budget=token_budget,
    )
    evidence = packet["evidence"]
    evidence_tokens = [set(_tokens(str(item["text"]))) for item in evidence]
    normalized_evidence = [re.sub(r"\s+", " ", str(item["text"])).casefold() for item in evidence]
    statement_results: list[dict[str, object]] = []
    for statement in _answer_statements(answer):
        tokens = set(_tokens(statement))
        scored: list[tuple[float, int]] = []
        for index, candidate_tokens in enumerate(evidence_tokens):
            normalized_statement = re.sub(r"\s+", " ", statement).casefold()
            if normalized_statement and normalized_statement in normalized_evidence[index]:
                score = 1.0
            elif not tokens:
                score = 0.0
            else:
                score = len(tokens.intersection(candidate_tokens)) / len(tokens)
            scored.append((score, index))
        scored.sort(key=lambda value: (-value[0], value[1]))
        mapped = [index for score, index in scored if score >= 0.45]
        best_score, best_index = scored[0] if scored else (0.0, -1)
        statement_results.append(
            {
                "text": statement,
                "status": "candidate_evidence" if best_score >= 0.45 else "unknown",
                "lexical_coverage": round(best_score, 4),
                "evidence_index": best_index if best_index >= 0 else None,
                "evidence_indexes": mapped,
            }
        )

    requirements = list(packet["requirements"])
    requirement_to_evidence: list[list[int]] = [[] for _ in requirements]
    for evidence_index, hit in enumerate(evidence):
        for requirement_index in hit.get("requirements") or []:
            if 0 <= int(requirement_index) < len(requirement_to_evidence):
                requirement_to_evidence[int(requirement_index)].append(evidence_index)
    output_to_evidence = [list(item.get("evidence_indexes") or []) for item in statement_results]

    uncovered_requirements = [
        item
        for item in requirements
        if item["status"] not in {"evidence_found", "disagreement"}
    ]
    disagreements = [item for item in requirements if item["status"] == "disagreement"]
    unsupported_outputs = [item for item in statement_results if item["status"] == "unknown"]

    worst_residual: dict[str, object] | None = None
    if uncovered_requirements:
        worst = min(
            uncovered_requirements,
            key=lambda item: (int(item.get("candidate_count") or 0), int(item["index"])),
        )
        worst_residual = {
            "kind": "uncovered_requirement",
            "index": int(worst["index"]),
            "text": worst["text"],
        }
    elif unsupported_outputs:
        first = unsupported_outputs[0]
        worst_residual = {
            "kind": "unsupported_output",
            "index": statement_results.index(first),
            "text": first["text"],
        }

    clarification_needed = bool(disagreements) or bool(packet.get("clarification_needed"))
    if clarification_needed:
        result = "clarification_needed"
    elif uncovered_requirements or unsupported_outputs:
        result = "residuals_open"
    else:
        result = "match_move_complete"

    return {
        "schema": "rso-match-move-audit/v2",
        "project": packet["project"],
        "request": request,
        "requirement_coverage": requirements,
        "output_claim_coverage": statement_results,
        "matrix": {
            "requirement_to_evidence": requirement_to_evidence,
            "output_to_evidence": output_to_evidence,
        },
        "residuals": {
            "uncovered_requirements": uncovered_requirements,
            "unsupported_outputs": unsupported_outputs,
            "disagreements": disagreements,
        },
        "worst_residual": worst_residual,
        "partition": packet.get("partition"),
        "clarification_needed": clarification_needed,
        "result": result,
        "warning": "Lexical coverage locates candidate evidence; it does not prove factual correctness.",
        "context_packet_hash": packet["packet_hash"],
    }
