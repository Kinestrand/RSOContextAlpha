"""Record a dated, attributed decision as a markdown file in the project.

Relay (or any chat) decisions become ordinary project documents under
docs/decisions/. RSO then indexes them like any other tracked file; no
database is shared with Relay or Graft.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from .db import Database
from .ingest import contains_sensitive_content, ingest_project


def slugify(title: str, max_length: int = 60) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(title).casefold()).strip("-")
    slug = slug[:max_length].strip("-")
    return slug or "decision"


def _one_line(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def record_decision(
    workspace: str | Path,
    *,
    title: str,
    decision: str,
    author: str,
    source: str | None = None,
    day: str | None = None,
    ingest: bool = False,
    database: Database | None = None,
) -> dict[str, object]:
    root = Path(workspace).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Workspace is not a directory: {root}")
    title_text = _one_line(title)
    author_text = _one_line(author)
    decision_text = str(decision or "").strip()
    if not title_text:
        raise ValueError("--title is required")
    if not decision_text:
        raise ValueError("--decision is required")
    if not author_text:
        raise ValueError("--author is required")
    stamp = date.fromisoformat(day) if day else date.today()
    for label, value in (("title", title_text), ("decision", decision_text), ("source", source or "")):
        if contains_sensitive_content(value):
            raise ValueError(f"The {label} looks like it contains a secret; decisions are written to a project file")
    folder = root / "docs" / "decisions"
    folder.mkdir(parents=True, exist_ok=True)
    base = f"{stamp.isoformat()}-{slugify(title_text)}"
    target = folder / f"{base}.md"
    counter = 2
    while target.exists():
        target = folder / f"{base}-{counter}.md"
        counter += 1
    lines = [
        f"# Decision: {title_text}",
        "",
        f"- Date: {stamp.isoformat()}",
        f"- Author: {author_text}",
    ]
    if source and _one_line(source):
        lines.append(f"- Source: {_one_line(source)}")
    lines.extend(["", "Decision: " + decision_text, ""])
    target.write_text("\n".join(lines), encoding="utf-8")
    result: dict[str, object] = {
        "schema": "rso-decision-record/v1",
        "path": str(target),
        "relative_path": target.relative_to(root).as_posix(),
        "date": stamp.isoformat(),
        "author": author_text,
        "title": title_text,
        "ingested": False,
    }
    if ingest:
        if database is None:
            raise ValueError("--ingest needs a database")
        ingested = ingest_project(database, root, agent=author_text, only_paths=[str(target)])
        result["ingested"] = True
        result["ingest"] = {"project": ingested.get("project"), "counters": ingested.get("counters")}
        result["note"] = (
            "Only this decision file was refreshed. If the project is a Git repository, "
            "commit or track the file so full ingests (git ls-files) keep it."
        )
    return result
