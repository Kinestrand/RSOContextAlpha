from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from .config import (
    DOCUMENT_EXTENSIONS,
    IGNORED_DIR_NAMES,
    TEXT_EXTENSIONS,
    Limits,
    git_executable,
    is_generated_path,
    is_sensitive_path,
)
from .db import Database, batched, sql_batch_size, delete_fts_for_chunks, fts_rowids_for_chunks, insert_fts, json_text
from .identity import register_project, sha256_file, sha256_text, utc_now
from .pointers import slice_source_lines


NODE_NAMESPACE = uuid.UUID("55f724f6-aaed-459f-8b3f-0aa177ca9cf4")
CLAIM_NAMESPACE = uuid.UUID("bb44190c-303c-4f80-8f8b-145ccbcd8210")

CLAIM_PATTERN = re.compile(
    r"\b(must|should|shall|required|approved|decision|authoritative|canonical|"
    r"do not|don't|never|prohibited|blocked|supersedes?)\b",
    re.IGNORECASE,
)

PRIVATE_KEY_PATTERN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
CREDENTIAL_ASSIGNMENT_PATTERN = re.compile(
    r"(?im)^\s*[\"']?[A-Za-z0-9_.-]*(?:api[_-]?key|access[_-]?token|"
    r"refresh[_-]?token|client[_-]?secret|password|passwd|private[_-]?key)"
    r"[A-Za-z0-9_.-]*[\"']?\s*[:=]\s*[\"']?([^\"'\s,;#]{8,})"
)
SAFE_PLACEHOLDER_PREFIXES = (
    "${",
    "<",
    "change-me",
    "changeme",
    "dummy",
    "example",
    "placeholder",
    "redacted",
    "re.compile(",
    "getenv(",
    "os.environ",
    "settings.",
    "your-",
    "your_",
    "xxxxx",
)

SYMBOL_PATTERNS = [
    re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE),
    re.compile(
        r"^\s*(?:export\s+)?(?:async\s+)?(?:function|class|interface|type)\s+"
        r"([A-Za-z_$][A-Za-z0-9_$]*)",
        re.MULTILINE,
    ),
    re.compile(r"^\s*(?:public\s+|private\s+|internal\s+)?(?:class|interface|struct)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE),
]


@dataclass(frozen=True)
class TextChunk:
    ordinal: int
    line_start: int
    line_end: int
    heading: str | None
    text: str


def _media_type(path: Path) -> str:
    if path.suffix.lower() == ".docx":
        return DOCX_MEDIA_TYPE
    if path.suffix.lower() == ".pdf":
        return PDF_MEDIA_TYPE
    if path.suffix.lower() in {".md", ".rst"}:
        return "text/markdown"
    if path.suffix.lower() in {".json"}:
        return "application/json"
    if path.suffix.lower() in {".yaml", ".yml"}:
        return "application/yaml"
    return "text/plain"


def file_exclusion_reason(path: Path, limits: Limits) -> str | None:
    """Why this path is not ingested. None means it is eligible. Does not read the body."""
    try:
        if path.is_symlink():
            return "symlink"
        if not path.is_file():
            return "unreadable"
        if is_sensitive_path(path):
            return "sensitive_name"
        if is_generated_path(path):
            return "generated"
        suffix = path.suffix.lower()
        if suffix not in TEXT_EXTENSIONS and suffix not in DOCUMENT_EXTENSIONS:
            return "unsupported_type"
        if path.stat().st_size > limits.max_file_bytes:
            return "too_large"
    except OSError:
        return "unreadable"
    return None


def is_supported_file(path: Path, limits: Limits) -> bool:
    return file_exclusion_reason(path, limits) is None


def _has_ignored_dir_part(path: Path, root: Path) -> bool:
    try:
        relative = path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return True
    return any(part.casefold() in IGNORED_DIR_NAMES for part in relative.parts)


def _git_ls_files(root: Path) -> list[Path] | None:
    # Only a positively identified non-repository may fall back to a walk.
    # Missing/broken Git must never widen the tracked-file boundary.
    git_environment = dict(os.environ, LC_ALL="C", LANG="C")
    try:
        result = subprocess.run(
            [git_executable(), "-C", str(root), "ls-files", "-z", "--cached"],
            check=False,
            capture_output=True,
            timeout=60,
            env=git_environment,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (FileNotFoundError, subprocess.SubprocessError, OSError) as error:
        raise RuntimeError(
            "Git file enumeration failed; ingestion stopped without walking untracked files. "
            f"Git could not be run ({error}). Install Git, or set RSO_GIT to git's full path "
            "in the MCP entry's env and restart the host."
        ) from error
    if result.returncode != 0:
        metadata_present = any(os.path.lexists(folder / ".git") for folder in (root, *root.parents))
        explicit_git = any(os.environ.get(name) for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"))
        not_repository = b"not a git repository (or any of the parent directories): .git" in result.stderr
        if result.returncode == 128 and not_repository and not metadata_present and not explicit_git:
            return None
        raise RuntimeError("Git file enumeration failed; ingestion stopped without walking untracked files")
    resolved_root = root.resolve()
    files: list[Path] = []
    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        relative = raw.decode("utf-8", errors="surrogateescape")
        candidate = root / relative
        try:
            resolved = candidate.resolve()
            resolved.relative_to(resolved_root)
        except (OSError, ValueError):
            continue
        files.append(candidate)
    return files


def _relative_display(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        try:
            return path.resolve().relative_to(root.resolve()).as_posix()
        except (OSError, ValueError):
            return path.name


class _Coverage:
    def __init__(self, enumeration: str, gap_limit: int):
        self.enumeration = enumeration
        self.complete = True
        self.truncated = False
        self.gap_limit = max(1, int(gap_limit))
        self.counts = {
            "enumerated": 0,
            "eligible": 0,
            "ignored_dir": 0,
            "unsupported_type": 0,
            "sensitive_name": 0,
            "too_large": 0,
            "symlink": 0,
            "unreadable": 0,
            "sensitive_content": 0,
            "generated": 0,
            "stat_error": 0,
        }
        self.gaps: list[dict[str, str]] = []

    def note(self, path: Path, root: Path, reason: str) -> None:
        self.counts[reason] = self.counts.get(reason, 0) + 1
        if len(self.gaps) < self.gap_limit:
            self.gaps.append({"path": _relative_display(path, root), "reason": reason})
        else:
            self.truncated = True

    def as_dict(self) -> dict[str, object]:
        return {
            "schema": "rso-ingest-coverage/v1",
            "enumeration": self.enumeration,
            "complete": self.complete,
            "truncated": self.truncated,
            "counts": dict(self.counts),
            "gaps": list(self.gaps),
            "note": (
                "A clean report means no recorded gap within the allowed enumeration, "
                "not universal completeness. Untracked and ignored files remain outside "
                "the corpus. Forbidden directories are not walked to fill this list."
            ),
        }


def _walk_project_files(root: Path, limits: Limits, coverage: _Coverage | None = None) -> list[Path]:
    files: list[Path] = []
    for current, dirnames, filenames in os.walk(root):
        kept: list[str] = []
        for name in sorted(dirnames):
            nested_checkout = os.path.lexists(os.path.join(current, name, ".git"))
            if name.casefold() in IGNORED_DIR_NAMES or name.startswith(".") or nested_checkout:
                if coverage is not None:
                    coverage.note(Path(current) / name, root, "ignored_dir")
                continue
            kept.append(name)
        dirnames[:] = kept
        for filename in sorted(filenames):
            path = Path(current) / filename
            if coverage is not None:
                coverage.counts["enumerated"] += 1
            if _has_ignored_dir_part(path, root):
                if coverage is not None:
                    coverage.note(path, root, "ignored_dir")
                continue
            reason = file_exclusion_reason(path, limits)
            if reason is not None:
                if coverage is not None:
                    coverage.note(path, root, reason)
                continue
            files.append(path)
            if coverage is not None:
                coverage.counts["eligible"] += 1
            if len(files) >= limits.max_files_per_project:
                if coverage is not None:
                    coverage.complete = False
                return files
    return files


def enumerate_project_files(root: Path, limits: Limits) -> tuple[list[Path], _Coverage]:
    """Eligible files plus a bounded coverage report for this enumeration only."""
    tracked = _git_ls_files(root)
    if tracked is None:
        coverage = _Coverage("bounded_walk", limits.coverage_gap_limit)
        files = _walk_project_files(root, limits, coverage)
        return files, coverage
    coverage = _Coverage("git_cached", limits.coverage_gap_limit)
    files: list[Path] = []
    for path in sorted(tracked, key=lambda item: os.path.normcase(str(item))):
        coverage.counts["enumerated"] += 1
        if _has_ignored_dir_part(path, root):
            coverage.note(path, root, "ignored_dir")
            continue
        reason = file_exclusion_reason(path, limits)
        if reason is not None:
            coverage.note(path, root, reason)
            continue
        files.append(path)
        coverage.counts["eligible"] += 1
        if len(files) >= limits.max_files_per_project:
            coverage.complete = False
            break
    return files, coverage


def iter_project_files(root: Path, limits: Limits) -> list[Path]:
    files, _coverage = enumerate_project_files(root, limits)
    return files


def _decode_text(path: Path) -> str:
    return _decode_bytes(path.read_bytes())


def _decode_bytes(data: bytes) -> str:
    if b"\x00" in data[:4096]:
        raise ValueError("binary content")
    for encoding in ("utf-8-sig", "utf-8", "utf-16", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        data = archive.read("word/document.xml")
    root = ElementTree.fromstring(data)
    paragraphs: list[str] = []
    for paragraph in root.iter():
        if not paragraph.tag.endswith("}p"):
            continue
        parts: list[str] = []
        for node in paragraph.iter():
            if node.tag.endswith("}t") and node.text:
                parts.append(node.text)
            elif node.tag.endswith("}tab"):
                parts.append("\t")
            elif node.tag.endswith("}br") or node.tag.endswith("}cr"):
                parts.append("\n")
        text = "".join(parts).strip()
        if text:
            paragraphs.append(text)
    return "\n\n".join(paragraphs)


PDF_MEDIA_TYPE = "application/pdf"
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
EXTRACTED_MEDIA_TYPES = frozenset({DOCX_MEDIA_TYPE, PDF_MEDIA_TYPE})
PDF_MAX_PAGES = 500
PDF_TIMEOUT_SECONDS = 60


class PdfTextUnavailable(ValueError):
    """No PDF text extractor is installed, or extraction failed."""


def _pdf_text_pdftotext(path: Path) -> str | None:
    import shutil

    tool = shutil.which("pdftotext")
    if not tool:
        return None
    try:
        process = subprocess.Popen(
            [tool, "-enc", "UTF-8", "-l", str(PDF_MAX_PAGES), str(path), "-"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        return None
    try:
        stdout, _stderr = process.communicate(timeout=PDF_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        for stream in (process.stdout, process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        raise PdfTextUnavailable("pdftotext timed out")
    if process.returncode != 0:
        raise PdfTextUnavailable("pdftotext failed")
    return stdout.decode("utf-8", errors="replace").replace("\f", "\n")


def _pdf_text_pypdf(path: Path) -> str | None:
    try:
        import pypdf  # type: ignore
    except ImportError:
        try:
            import PyPDF2 as pypdf  # type: ignore
        except ImportError:
            return None
    try:
        reader = pypdf.PdfReader(str(path))
        pages = []
        for page in list(reader.pages)[:PDF_MAX_PAGES]:
            pages.append(page.extract_text() or "")
    except Exception as error:  # malformed or encrypted PDFs
        raise PdfTextUnavailable(f"PDF text extraction failed: {error}") from error
    return "\n\n".join(pages)


def pdf_extractor_available() -> str | None:
    import shutil

    if shutil.which("pdftotext"):
        return "pdftotext"
    try:
        import pypdf  # type: ignore  # noqa: F401

        return "pypdf"
    except ImportError:
        try:
            import PyPDF2  # type: ignore  # noqa: F401

            return "PyPDF2"
        except ImportError:
            return None


def _pdf_text(path: Path) -> str:
    """Extract text from a PDF with pdftotext (poppler) or pypdf when present."""
    text = _pdf_text_pdftotext(path)
    if text is None:
        text = _pdf_text_pypdf(path)
    if text is None:
        raise PdfTextUnavailable("no PDF text extractor (install poppler-utils or pypdf)")
    if b"\x00" in text[:4096].encode("utf-8", errors="replace"):
        text = text.replace("\x00", "")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return _docx_text(path)
    if suffix == ".pdf":
        return _pdf_text(path)
    return _decode_text(path)


def contains_sensitive_content(text: str) -> bool:
    if PRIVATE_KEY_PATTERN.search(text):
        return True
    for match in CREDENTIAL_ASSIGNMENT_PATTERN.finditer(text):
        value = match.group(1).strip().casefold()
        if value and not value.startswith(SAFE_PLACEHOLDER_PREFIXES):
            return True
    return False


def chunk_text(text: str, max_characters: int = 1_600) -> list[TextChunk]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    chunks: list[TextChunk] = []
    buffer: list[str] = []
    start_line = 1
    current_heading: str | None = None

    def flush(end_line: int) -> None:
        nonlocal buffer, start_line
        value = "\n".join(buffer).strip()
        if value:
            chunks.append(
                TextChunk(
                    ordinal=len(chunks),
                    line_start=start_line,
                    line_end=max(start_line, end_line),
                    heading=current_heading,
                    text=value,
                )
            )
        buffer = []

    for index, line in enumerate(lines, start=1):
        markdown_heading = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*$", line)
        if markdown_heading:
            if buffer:
                flush(index - 1)
            current_heading = markdown_heading.group(1).strip()
            start_line = index

        projected = len("\n".join(buffer)) + len(line) + 1
        if buffer and projected > max_characters:
            flush(index - 1)
            start_line = index
        if not buffer:
            start_line = index
        buffer.append(line)

        if not line.strip() and len("\n".join(buffer)) >= max_characters // 3:
            flush(index)
            start_line = index + 1

    if buffer:
        flush(len(lines))
    return chunks


def _canonical_name(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip()).casefold()


def _node_id(project_id: str, kind: str, canonical_name: str) -> str:
    return str(uuid.uuid5(NODE_NAMESPACE, f"{project_id}:{kind}:{canonical_name}"))


def _upsert_node(
    connection,
    *,
    project_id: str,
    kind: str,
    name: str,
    trust_state: str = "observed",
    properties: dict[str, object] | None = None,
) -> str:
    canonical = _canonical_name(name)
    node_id = _node_id(project_id, kind, canonical)
    now = utc_now()
    connection.execute(
        "INSERT INTO nodes(id,project_id,kind,canonical_name,display_name,trust_state,"
        "properties_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET display_name=excluded.display_name,"
        "properties_json=excluded.properties_json,updated_at=excluded.updated_at",
        (
            node_id,
            project_id,
            kind,
            canonical,
            name,
            trust_state,
            json_text(properties or {}),
            now,
            now,
        ),
    )
    return node_id


def _upsert_edge(
    connection,
    *,
    project_id: str,
    subject_id: str,
    predicate: str,
    object_id: str,
    evidence_chunk_id: int | None,
    rule_id: str,
    trust_state: str = "observed",
) -> None:
    connection.execute(
        "INSERT OR IGNORE INTO edges(project_id,subject_id,predicate,object_id,trust_state,"
        "evidence_chunk_id,rule_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
        (
            project_id,
            subject_id,
            predicate,
            object_id,
            trust_state,
            evidence_chunk_id,
            rule_id,
            utc_now(),
        ),
    )


DOC_CLAIM_SUFFIXES = {".md", ".markdown", ".rst", ".txt", ".docx", ".pdf", ".tex"}
DOC_CLAIM_NAMES = {"agents.md", "claude.md", "gemini.md"}
NON_CLAIM_DIR_NAMES = {
    "test", "tests", "testing", "__tests__", "fixture", "fixtures", "testdata",
    "__fixtures__", "spec", "specs", "archive", "archives",
}


def is_claim_source(relative_path: str) -> bool:
    """Claims come from documentation and policy files only.

    Source code, JSON/config and test files used to produce most observed
    claims ("required": true, error strings), burying real project rules.
    """
    parts = [part.casefold() for part in str(relative_path).replace("\\", "/").split("/") if part]
    if not parts:
        return False
    name = parts[-1]
    if any(part in NON_CLAIM_DIR_NAMES for part in parts[:-1]):
        return False
    if name.startswith("test_") or name.endswith(("_test.py", ".test.ts", ".test.js", ".spec.ts", ".spec.js")):
        return False
    if name in DOC_CLAIM_NAMES or name.startswith("readme"):
        return True
    if "docs" in parts[:-1] or "doc" in parts[:-1] or "decisions" in parts[:-1]:
        return Path(name).suffix in DOC_CLAIM_SUFFIXES
    return Path(name).suffix in DOC_CLAIM_SUFFIXES


def _extract_graph(
    connection,
    *,
    project_id: str,
    source_id: int,
    relative_path: str,
    chunk_id: int,
    chunk: TextChunk,
    with_graph: bool = False,
    extract_claims: bool = True,
) -> tuple[int, int]:
    """Record claims for a chunk; write graph nodes/edges only when asked.

    Default ingest is lean: containment is already modeled by foreign keys
    (chunks -> source_versions -> sources -> projects) and code symbols belong
    to Graft, so the per-chunk ``contains`` edges and ``symbol`` nodes are only
    written with ``with_graph=True`` (CLI ``ingest --with-graph``).
    """
    entity_count = 0
    claim_count = 0
    source_node = None
    if with_graph:
        project_node = _upsert_node(
            connection,
            project_id=project_id,
            kind="project",
            name=project_id,
            properties={"project_id": project_id},
        )
        source_node = _upsert_node(
            connection,
            project_id=project_id,
            kind="source",
            name=relative_path,
            properties={"source_id": source_id, "relative_path": relative_path},
        )
        _upsert_edge(
            connection,
            project_id=project_id,
            subject_id=project_node,
            predicate="contains",
            object_id=source_node,
            evidence_chunk_id=chunk_id,
            rule_id="structure.project-source.v1",
        )

        if chunk.heading:
            heading_node = _upsert_node(
                connection,
                project_id=project_id,
                kind="topic",
                name=chunk.heading,
                properties={"heading": chunk.heading},
            )
            _upsert_edge(
                connection,
                project_id=project_id,
                subject_id=source_node,
                predicate="has_topic",
                object_id=heading_node,
                evidence_chunk_id=chunk_id,
                rule_id="structure.heading.v1",
            )
            entity_count += 1

        symbols: set[str] = set()
        for pattern in SYMBOL_PATTERNS:
            symbols.update(pattern.findall(chunk.text))
        for symbol in sorted(symbols, key=str.casefold):
            symbol_node = _upsert_node(
                connection,
                project_id=project_id,
                kind="symbol",
                name=symbol,
                properties={"declared_in": relative_path},
            )
            _upsert_edge(
                connection,
                project_id=project_id,
                subject_id=source_node,
                predicate="declares",
                object_id=symbol_node,
                evidence_chunk_id=chunk_id,
                rule_id="structure.symbol.v1",
            )
            entity_count += 1

    if not extract_claims:
        return entity_count, claim_count

    statements = re.split(r"(?<=[.!?])\s+|\n+", chunk.text)
    for statement in statements:
        display = re.sub(r"\s+", " ", statement).strip()
        if len(display) < 12 or len(display) > 600 or not CLAIM_PATTERN.search(display):
            continue
        normalized = _canonical_name(display)
        claim_id = str(uuid.uuid5(CLAIM_NAMESPACE, f"{project_id}:{normalized}"))
        now = utc_now()
        connection.execute(
            "INSERT INTO claims(id,project_id,normalized_text,display_text,trust_state,created_by,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET display_text=excluded.display_text,updated_at=excluded.updated_at",
            (claim_id, project_id, normalized, display, "observed", "deterministic.rule.v1", now, now),
        )
        connection.execute(
            "INSERT OR IGNORE INTO claim_evidence(claim_id,chunk_id,relation) VALUES(?,?,?)",
            (claim_id, chunk_id, "states"),
        )
        claim_count += 1
        if with_graph:
            if source_node is None:
                source_node = _upsert_node(
                    connection,
                    project_id=project_id,
                    kind="source",
                    name=relative_path,
                    properties={"source_id": source_id, "relative_path": relative_path},
                )
            claim_node = _upsert_node(
                connection,
                project_id=project_id,
                kind="claim",
                name=normalized,
                properties={"claim_id": claim_id, "display_text": display},
            )
            _upsert_edge(
                connection,
                project_id=project_id,
                subject_id=source_node,
                predicate="states",
                object_id=claim_node,
                evidence_chunk_id=chunk_id,
                rule_id="claim.modal.v1",
            )

    return entity_count, claim_count


INGEST_BATCH_FILES = 200


@dataclass
class _PreparedFile:
    path_obj: Path
    resolved_path: str
    relative_path: str
    size_bytes: int
    mtime_ns: int
    text: str
    content_hash: str


def _read_text_and_hash(path: Path) -> tuple[str, str]:
    """Read a file once: its sha256 (same as sha256_file) and its text."""
    data = path.read_bytes()
    content_hash = hashlib.sha256(data).hexdigest()
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return _docx_text(path), content_hash
    if suffix == ".pdf":
        return _pdf_text(path), content_hash
    return _decode_bytes(data), content_hash


def _rebuild_version_chunks(
    connection,
    *,
    version_id: int,
    text: str,
    project_id: str,
    source_id: int,
    relative_path: str,
    limits: Limits,
    counters: dict[str, int],
    with_graph: bool,
) -> None:
    seen_chunk_hashes: set[str] = set()
    for chunk in chunk_text(text, limits.chunk_characters):
        chunk_hash = sha256_text(chunk.text)
        if chunk_hash in seen_chunk_hashes:
            counters["chunks_deduplicated"] += 1
            continue
        seen_chunk_hashes.add(chunk_hash)
        chunk_cursor = connection.execute(
            "INSERT INTO chunks(source_version_id,ordinal,line_start,line_end,heading,text,chunk_hash) "
            "VALUES(?,?,?,?,?,?,?)",
            (version_id, chunk.ordinal, chunk.line_start, chunk.line_end, chunk.heading, "", chunk_hash),
        )
        chunk_id = int(chunk_cursor.lastrowid)
        insert_fts(
            connection,
            text=chunk.text,
            heading=chunk.heading or "",
            path=relative_path,
            project_id=project_id,
            chunk_id=chunk_id,
        )
        entity_count, claim_count = _extract_graph(
            connection,
            project_id=project_id,
            source_id=source_id,
            relative_path=relative_path,
            chunk_id=chunk_id,
            chunk=chunk,
            with_graph=with_graph,
            extract_claims=is_claim_source(relative_path),
        )
        counters["chunks_added"] += 1
        counters["entities_observed"] += entity_count
        counters["claims_observed"] += claim_count


def _write_prepared(
    connection,
    item: _PreparedFile,
    *,
    project_id: str,
    now: str,
    limits: Limits,
    ingest_paths: set[str],
    counters: dict[str, int],
    with_graph: bool = False,
) -> None:
    """Write one changed file. Runs inside a write transaction; never reads the file."""
    path_obj = item.path_obj
    resolved_path = item.resolved_path
    relative_path = item.relative_path
    content_hash = item.content_hash
    text = item.text
    source = connection.execute(
        "SELECT * FROM sources WHERE project_id=? AND resolved_path=?",
        (project_id, resolved_path),
    ).fetchone()
    if source is not None and source["current_hash"] == content_hash:
        connection.execute(
            "UPDATE sources SET size_bytes=?,mtime_ns=?,active=1,last_seen=? WHERE id=?",
            (item.size_bytes, item.mtime_ns, now, source["id"]),
        )
        counters["files_unchanged"] += 1
        return
    if source is None:
        hash_matches = connection.execute(
            "SELECT * FROM sources WHERE project_id=? AND current_hash=?",
            (project_id, content_hash),
        ).fetchall()
        rename_source = None
        if len(hash_matches) == 1:
            candidate = hash_matches[0]
            if os.path.normcase(str(candidate["resolved_path"])) not in ingest_paths:
                rename_source = candidate
        if rename_source is not None:
            source_id = int(rename_source["id"])
            connection.execute(
                "UPDATE sources SET resolved_path=?,relative_path=?,media_type=?,"
                "size_bytes=?,mtime_ns=?,active=1,last_seen=? WHERE id=?",
                (resolved_path, relative_path, _media_type(path_obj), item.size_bytes,
                 item.mtime_ns, now, source_id),
            )
            chunk_ids = [
                int(row[0])
                for row in connection.execute(
                    "SELECT c.id FROM chunks c "
                    "JOIN source_versions v ON v.id=c.source_version_id "
                    "WHERE v.source_id=? AND v.content_hash=?",
                    (source_id, rename_source["current_hash"]),
                )
            ]
            from .db import chunk_fts_is_contentless

            if chunk_fts_is_contentless(connection):
                # A contentless index cannot update stored column values:
                # re-index the renamed file's current chunks under the new path.
                delete_fts_for_chunks(connection, chunk_ids)
                for row in connection.execute(
                    "SELECT c.id, c.text, c.heading, c.line_start, c.line_end FROM chunks c "
                    "JOIN source_versions v ON v.id=c.source_version_id "
                    "WHERE v.source_id=? AND v.content_hash=? ORDER BY c.ordinal",
                    (source_id, rename_source["current_hash"]),
                ).fetchall():
                    plate = slice_source_lines(item.text, int(row["line_start"]), int(row["line_end"]))
                    insert_fts(
                        connection,
                        text=plate or (row["text"] or ""),
                        heading=row["heading"] or "",
                        path=relative_path,
                        project_id=project_id,
                        chunk_id=int(row["id"]),
                    )
            else:
                for batch in batched(
                    fts_rowids_for_chunks(connection, chunk_ids), sql_batch_size(connection, reserve=9)
                ):
                    placeholders = ",".join("?" for _ in batch)
                    connection.execute(
                        f"UPDATE chunk_fts SET path=? WHERE rowid IN ({placeholders})",
                        (relative_path, *batch),
                    )
            counters["files_renamed"] += 1
            return
        cursor = connection.execute(
            "INSERT INTO sources(project_id,resolved_path,relative_path,media_type,current_hash,"
            "size_bytes,mtime_ns,active,first_seen,last_seen) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (project_id, resolved_path, relative_path, _media_type(path_obj), content_hash,
             item.size_bytes, item.mtime_ns, 1, now, now),
        )
        source_id = int(cursor.lastrowid)
        counters["files_added"] += 1
    else:
        source_id = int(source["id"])
        old_chunk_ids = [
            int(row[0])
            for row in connection.execute(
                "SELECT c.id FROM chunks c JOIN source_versions v ON v.id=c.source_version_id "
                "WHERE v.source_id=?",
                (source_id,),
            )
        ]
        if old_chunk_ids:
            delete_fts_for_chunks(connection, old_chunk_ids)
        connection.execute(
            "UPDATE sources SET relative_path=?,media_type=?,current_hash=?,size_bytes=?,"
            "mtime_ns=?,active=1,last_seen=? WHERE id=?",
            (relative_path, _media_type(path_obj), content_hash, item.size_bytes,
             item.mtime_ns, now, source_id),
        )
        counters["files_updated"] += 1

    version = connection.execute(
        "SELECT id FROM source_versions WHERE source_id=? AND content_hash=?",
        (source_id, content_hash),
    ).fetchone()
    if version is None:
        version_cursor = connection.execute(
            "INSERT INTO source_versions(source_id,content_hash,observed_at,text_length) "
            "VALUES(?,?,?,?)",
            (source_id, content_hash, now, len(text)),
        )
        version_id = int(version_cursor.lastrowid)
        seen_chunk_hashes: set[str] = set()
        for chunk in chunk_text(text, limits.chunk_characters):
            chunk_hash = sha256_text(chunk.text)
            # Content dedup: a span repeated inside one file is indexed once.
            if chunk_hash in seen_chunk_hashes:
                counters["chunks_deduplicated"] += 1
                continue
            seen_chunk_hashes.add(chunk_hash)
            chunk_cursor = connection.execute(
                "INSERT INTO chunks(source_version_id,ordinal,line_start,line_end,heading,text,chunk_hash) "
                "VALUES(?,?,?,?,?,?,?)",
                (version_id, chunk.ordinal, chunk.line_start, chunk.line_end, chunk.heading, "", chunk_hash),
            )
            chunk_id = int(chunk_cursor.lastrowid)
            insert_fts(
                connection,
                text=chunk.text,
                heading=chunk.heading or "",
                path=relative_path,
                project_id=project_id,
                chunk_id=chunk_id,
            )
            entity_count, claim_count = _extract_graph(
                connection,
                project_id=project_id,
                source_id=source_id,
                relative_path=relative_path,
                chunk_id=chunk_id,
                chunk=chunk,
                with_graph=with_graph,
                extract_claims=is_claim_source(relative_path),
            )
            counters["chunks_added"] += 1
            counters["entities_observed"] += entity_count
            counters["claims_observed"] += claim_count
    else:
        version_id = int(version["id"])
        existing_rows = connection.execute(
            "SELECT id,text,heading,line_start,line_end FROM chunks "
            "WHERE source_version_id=? ORDER BY ordinal",
            (version_id,),
        ).fetchall()
        if not existing_rows:
            # The version was pruned as superseded history; rebuild its chunks
            # from the live text (same content hash) and index them again.
            _rebuild_version_chunks(
                connection,
                version_id=version_id,
                text=text,
                project_id=project_id,
                source_id=source_id,
                relative_path=relative_path,
                limits=limits,
                counters=counters,
                with_graph=with_graph,
            )
        for row in existing_rows:
            plate = slice_source_lines(text, int(row["line_start"]), int(row["line_end"]))
            fts_body = plate or (row["text"] or "")
            insert_fts(
                connection,
                text=fts_body,
                heading=row["heading"] or "",
                path=relative_path,
                project_id=project_id,
                chunk_id=int(row["id"]),
            )
    if source is not None:
        from .prune import prune_superseded_for_source

        pruned = prune_superseded_for_source(connection, source_id)
        counters["superseded_chunks_pruned"] = counters.get("superseded_chunks_pruned", 0) + pruned["chunks"]


def ingest_project(
    database: Database,
    path: str | Path,
    *,
    agent: str = "observer",
    external_id: str | None = None,
    limits: Limits | None = None,
    scope: str = "project",
    only_paths: list[str | Path] | None = None,
    batch_files: int = INGEST_BATCH_FILES,
    with_graph: bool = False,
) -> dict[str, object]:
    """Incrementally ingest one project.

    Reading, hashing and chunk preparation happen outside the write lock.
    Unchanged files cause no writes. Changed files are written in batched
    transactions of ``batch_files`` so other tools get the lock between
    batches. ``only_paths`` refreshes just those files and never deactivates
    anything else.
    """
    limits = limits or Limits()
    registration = register_project(
        database, path, agent=agent, external_id=external_id, scope=scope
    )
    project = registration["project"]
    project_id = str(project["id"])
    root = Path(str(registration["identity"]["resolved_path"]))
    if only_paths is None:
        files, coverage = enumerate_project_files(root, limits)
    else:
        coverage = _Coverage("explicit_paths", limits.coverage_gap_limit)
        files = []
        for raw in only_paths:
            candidate = Path(raw)
            if not candidate.is_absolute():
                candidate = root / candidate
            coverage.counts["enumerated"] += 1
            if _has_ignored_dir_part(candidate, root):
                coverage.note(candidate, root, "ignored_dir")
                continue
            reason = file_exclusion_reason(candidate, limits)
            if reason is not None:
                coverage.note(candidate, root, reason)
                continue
            files.append(candidate)
            coverage.counts["eligible"] += 1
    now = utc_now()
    seen_paths: set[str] = set()
    counters = {
        "files_seen": len(files),
        "files_added": 0,
        "files_updated": 0,
        "files_unchanged": 0,
        "files_skipped": 0,
        "files_removed": 0,
        "files_renamed": 0,
        "chunks_added": 0,
        "chunks_deduplicated": 0,
        "entities_observed": 0,
        "claims_observed": 0,
        "superseded_chunks_pruned": 0,
        "write_batches": 0,
    }
    ingest_paths: set[str] = set()
    for candidate in files:
        try:
            ingest_paths.add(os.path.normcase(str(candidate.resolve())))
        except OSError:
            continue

    # One read for every known source; no lock held.
    with database.connect() as connection:
        known = {
            os.path.normcase(str(row["resolved_path"])): dict(row)
            for row in connection.execute(
                "SELECT id,resolved_path,size_bytes,mtime_ns,current_hash,active "
                "FROM sources WHERE project_id=?",
                (project_id,),
            )
        }

    prepared: list[_PreparedFile] = []
    for path_obj in files:
        try:
            resolved_path = str(path_obj.resolve())
            stat = path_obj.stat()
            relative_path = path_obj.relative_to(root).as_posix()
        except (OSError, ValueError):
            try:
                resolved_path = str(path_obj.resolve())
                relative_path = Path(resolved_path).relative_to(root).as_posix()
                stat = path_obj.stat()
            except (OSError, ValueError):
                counters["files_skipped"] += 1
                coverage.note(path_obj, root, "stat_error")
                continue
        key = os.path.normcase(resolved_path)
        source = known.get(key)
        if (
            source is not None
            and source["active"]
            and source["size_bytes"] == stat.st_size
            and source["mtime_ns"] == stat.st_mtime_ns
        ):
            seen_paths.add(key)
            counters["files_unchanged"] += 1
            continue
        try:
            text, content_hash = _read_text_and_hash(path_obj)
            if contains_sensitive_content(text):
                counters["files_skipped"] += 1
                coverage.note(path_obj, root, "sensitive_content")
                continue
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, ElementTree.ParseError):
            counters["files_skipped"] += 1
            coverage.note(path_obj, root, "unreadable")
            continue
        seen_paths.add(key)
        prepared.append(
            _PreparedFile(path_obj, resolved_path, relative_path, stat.st_size, stat.st_mtime_ns,
                          text, content_hash)
        )

    changed = False
    size = max(1, int(batch_files))
    for offset in range(0, len(prepared), size):
        batch = prepared[offset : offset + size]
        before = counters["files_added"] + counters["files_updated"] + counters["files_renamed"]
        with database.transaction() as connection:
            for item in batch:
                _write_prepared(
                    connection, item, project_id=project_id, now=now, limits=limits,
                    ingest_paths=ingest_paths, counters=counters,
                    with_graph=with_graph,
                )
            after = counters["files_added"] + counters["files_updated"] + counters["files_renamed"]
            if after != before:
                changed = True
                connection.execute("DELETE FROM cache WHERE project_id=?", (project_id,))
        counters["write_batches"] += 1

    with database.transaction() as connection:
        if only_paths is None:
            active_sources = connection.execute(
                "SELECT id,resolved_path FROM sources WHERE project_id=? AND active=1", (project_id,)
            ).fetchall()
            for source in active_sources:
                try:
                    Path(source["resolved_path"]).resolve().relative_to(root)
                except (OSError, ValueError):
                    # Another agent may use a different checkout of this canonical project.
                    continue
                if os.path.normcase(source["resolved_path"]) not in seen_paths:
                    connection.execute(
                        "UPDATE sources SET active=0,last_seen=? WHERE id=?", (now, source["id"])
                    )
                    counters["files_removed"] += 1
                    changed = True
        if changed:
            connection.execute(
                "UPDATE projects SET corpus_version=corpus_version+1,updated_at=? WHERE id=?",
                (now, project_id),
            )
            connection.execute("DELETE FROM cache WHERE project_id=?", (project_id,))
        connection.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (f"last_ingest:{project_id}", now),
        )
        project_row = dict(
            connection.execute(
                "SELECT id,display_name,scope,corpus_version FROM projects WHERE id=?", (project_id,)
            ).fetchone()
        )
    counters["write_batches"] += 1

    return {
        "project": project_row,
        "root": str(root),
        "changed": changed,
        "counters": counters,
        "coverage": coverage.as_dict(),
        "limits": json.loads(json.dumps(limits.__dict__)),
    }


def freshness_check(
    database: Database,
    path: str | Path,
    *,
    limits: Limits | None = None,
    max_listed: int = 20,
) -> dict[str, object]:
    """Read-only: compare tracked files with the ledger by size and mtime.

    Never takes the write lock and never reads file bodies.
    """
    from .identity import resolve_existing_project

    limits = limits or Limits()
    project = resolve_existing_project(database, path=path, project_id=None)
    project_id = str(project["id"])
    root = Path(path).expanduser().resolve()
    files, _coverage = enumerate_project_files(root, limits)
    with database.connect() as connection:
        known = {
            os.path.normcase(str(row["resolved_path"])): dict(row)
            for row in connection.execute(
                "SELECT resolved_path,size_bytes,mtime_ns,active FROM sources WHERE project_id=?",
                (project_id,),
            )
        }
    changed: list[str] = []
    new: list[str] = []
    seen: set[str] = set()
    for path_obj in files:
        try:
            resolved = str(path_obj.resolve())
            stat = path_obj.stat()
        except OSError:
            continue
        key = os.path.normcase(resolved)
        seen.add(key)
        row = known.get(key)
        if row is None or not row["active"]:
            new.append(resolved)
        elif row["size_bytes"] != stat.st_size or row["mtime_ns"] != stat.st_mtime_ns:
            changed.append(resolved)
    missing = 0
    for key, row in known.items():
        if not row["active"] or key in seen:
            continue
        try:
            Path(row["resolved_path"]).resolve().relative_to(root)
        except (OSError, ValueError):
            continue
        missing += 1
    return {
        "schema": "rso-freshness/v1",
        "project_id": project_id,
        "corpus_version": int(project.get("corpus_version") or 0),
        "files_checked": len(files),
        "changed": len(changed),
        "new": len(new),
        "missing": missing,
        "fresh": not changed and not new and not missing,
        "paths": (changed + new)[:max_listed],
        "_all_paths": changed + new,
    }


USE_REFRESH_MAX_FILES = 25


def use_workspace(
    database: Database,
    path: str | Path,
    *,
    agent: str,
    limits: Limits | None = None,
    max_refresh: int = USE_REFRESH_MAX_FILES,
) -> dict[str, object]:
    """Cheap entry for agents: never a whole-project ingest of a known project.

    An unregistered folder gets its first ingest. A known project gets a
    read-only freshness check; a few changed files are refreshed in one short
    batch, and a larger drift is reported with the ingest command to run.
    """
    try:
        fresh = freshness_check(database, path, limits=limits)
    except ValueError:
        result = ingest_project(database, path, agent=agent, limits=limits)
        result["mode"] = "initial_ingest"
        return result
    all_paths = list(fresh.pop("_all_paths"))
    if fresh["fresh"]:
        return {"mode": "fresh", "freshness": fresh}
    if all_paths and len(all_paths) <= max_refresh and not fresh["missing"]:
        result = ingest_project(database, path, agent=agent, limits=limits, only_paths=all_paths)
        result["mode"] = "targeted_refresh"
        result["freshness"] = fresh
        return result
    return {
        "mode": "stale",
        "freshness": fresh,
        "advice": f'Run: rso-context ingest --agent {agent} --path "{Path(path)}"',
    }
