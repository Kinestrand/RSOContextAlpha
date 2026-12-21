from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path


PROJECT_MARKERS = {
    ".git",
    "AGENTS.md",
    "pyproject.toml",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "composer.json",
    "Gemfile",
    "ProjectSettings",
}

TEXT_EXTENSIONS = {
    ".c",
    ".cc",
    ".cpp",
    ".cs",
    ".css",
    ".csv",
    ".go",
    ".h",
    ".hpp",
    ".html",
    ".ini",
    ".java",
    ".js",
    ".json",
    ".jsx",
    ".kt",
    ".lua",
    ".md",
    ".mjs",
    ".php",
    ".ps1",
    ".py",
    ".rb",
    ".rs",
    ".rst",
    ".scss",
    ".sh",
    ".sql",
    ".svelte",
    ".tex",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".vue",
    ".xml",
    ".yaml",
    ".yml",
}

DOCUMENT_EXTENSIONS = {".docx", ".pdf"}

IGNORED_DIR_NAMES = {
    ".git",
    ".hg",
    ".svn",
    ".idea",
    ".mypy_cache",
    ".pytest_cache",
    ".rso-context",
    ".tox",
    ".venv",
    ".vs",
    ".vscode",
    "__pycache__",
    "backup",
    "backups",
    "bower_components",
    "build",
    "coverage",
    "dist",
    "graft",
    "node_modules",
    "out",
    "output",
    "outputs",
    "private",
    "renders",
    "site-packages",
    "target",
    "temp",
    "third_party",
    "tmp",
    "vendor",
    "venv",
    "worktrees",
    ".worktrees",
}

# Generated or lock files: valid text, but noise for evidence retrieval.
GENERATED_FILE_NAMES = {
    "cargo.lock",
    "composer.lock",
    "gemfile.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "poetry.lock",
    "yarn.lock",
}
GENERATED_SUFFIXES = (".min.js", ".min.css", ".map", ".bundle.js")


def is_generated_path(path: Path) -> bool:
    name = path.name.casefold()
    return name in GENERATED_FILE_NAMES or name.endswith(GENERATED_SUFFIXES)

IGNORED_FILE_NAMES = {
    ".env",
    ".env.local",
    ".git-credentials",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "auth.json",
    "credentials.json",
    "id_dsa",
    "id_ed25519",
    "id_rsa",
    "secrets.json",
    "token.json",
}

SENSITIVE_SUFFIXES = {".key", ".p12", ".pfx", ".pem", ".jks", ".keystore", ".ppk"}

SENSITIVE_NAME_PATTERN = re.compile(
    r"(?:^|[._ -])(?:api[._ -]?keys?|access[._ -]?tokens?|auth|client[._ -]?secrets?|"
    r"credentials?|passwords?|passwd|private[._ -]?keys?|refresh[._ -]?tokens?|secrets?|tokens?)"
    r"(?:[._ -]|$)",
    re.IGNORECASE,
)

# Words that always mark a file as sensitive, whatever its type.
STRONG_SENSITIVE_NAME_PATTERN = re.compile(
    r"(?:^|[._ -])(?:api[._ -]?keys?|client[._ -]?secrets?|credentials?|passwords?|passwd|"
    r"private[._ -]?keys?|secrets?)(?:[._ -]|$)",
    re.IGNORECASE,
)

# "auth", "token" and "tokens" alone are ambiguous: auth-policy.md,
# token_budget.py and design-tokens.css are ordinary project files. They only
# exclude data-like files; documentation and source code rely on the
# content check (contains_sensitive_content) instead.
WEAK_SENSITIVE_NAME_PATTERN = re.compile(
    r"(?:^|[._ -])(?:access[._ -]?tokens?|auth|refresh[._ -]?tokens?|tokens?)(?:[._ -]|$)",
    re.IGNORECASE,
)

TOKEN_FILE_NAME_PATTERN = re.compile(
    r"(?:^|[._ -])(?:access|refresh)[._ -]?tokens?(?:[._ -]|$)",
    re.IGNORECASE,
)

WEAK_SENSITIVE_ALLOWED_SUFFIXES = {
    ".md", ".rst", ".txt", ".py", ".ts", ".js", ".css", ".tsx", ".jsx",
    ".mjs", ".scss", ".html", ".vue", ".svelte",
}


def is_sensitive_path(path: Path) -> bool:
    name = path.name.casefold()
    suffix = path.suffix.casefold()
    if name in IGNORED_FILE_NAMES or suffix in SENSITIVE_SUFFIXES:
        return True
    if name.startswith(".env"):
        return True
    if STRONG_SENSITIVE_NAME_PATTERN.search(name):
        return True
    if TOKEN_FILE_NAME_PATTERN.search(name):
        # access_token.txt / refresh-tokens.json name a stored credential.
        return True
    if WEAK_SENSITIVE_NAME_PATTERN.search(name):
        return suffix not in WEAK_SENSITIVE_ALLOWED_SUFFIXES
    return False


def git_executable() -> str:
    """The Git program to run, found even when a host strips PATH.

    Some MCP hosts replace the child environment with the entry's own env
    block, which leaves PATH without Git. Ingest then stops (it never walks a
    repository without Git) and identity falls back to a non-Git key, so the
    same checkout would register as a different project on that host.
    RSO_GIT wins, then PATH, then the standard Windows install folders.
    """
    configured = os.environ.get("RSO_GIT")
    if configured and Path(configured).is_file():
        return configured
    found = shutil.which("git")
    if found:
        return found
    if os.name == "nt":
        bases = [
            os.environ.get("ProgramW6432"),
            os.environ.get("ProgramFiles"),
            os.environ.get("ProgramFiles(x86)"),
            os.environ.get("LOCALAPPDATA") and str(Path(os.environ["LOCALAPPDATA"]) / "Programs"),
            os.environ.get("SystemDrive", "C:") + "\\Program Files",
        ]
        for base in bases:
            if not base:
                continue
            candidate = Path(base) / "Git" / "cmd" / "git.exe"
            if candidate.is_file():
                return str(candidate)
    return "git"


def default_home() -> Path:
    configured = os.environ.get("RSO_CONTEXT_HOME")
    if configured:
        return Path(configured).expanduser().resolve()
    if os.name == "nt":
        user_profile = os.environ.get("USERPROFILE")
        if user_profile:
            return Path(user_profile) / ".rso-context"
    try:
        home = Path.home()
    except RuntimeError as error:
        raise RuntimeError(
            "Cannot place the ledger: this process has no home directory. "
            "Set RSO_CONTEXT_HOME, or pass --db with an explicit path. "
            f"({error})"
        ) from error
    return home / ".local" / "share" / "rso-context-alpha"


def default_db_path() -> Path:
    return default_home() / "context.sqlite3"


def automatic_discovery_roots(cwd: Path | None = None) -> list[Path]:
    roots: list[Path] = []
    candidates: list[Path] = [cwd or Path.cwd()]
    configured = os.environ.get("RSO_CONTEXT_ROOTS")
    if configured:
        candidates.extend(Path(value) for value in configured.split(os.pathsep) if value)

    # Only cwd and RSO_CONTEXT_ROOTS. Do not scan Documents/Downloads/OneDrive by default.
    seen: set[str] = set()
    for candidate in candidates:
        try:
            resolved = candidate.expanduser().resolve()
        except OSError:
            continue
        key = os.path.normcase(str(resolved))
        if key in seen or not resolved.is_dir():
            continue
        seen.add(key)
        roots.append(resolved)
    return roots


@dataclass(frozen=True)
class Limits:
    max_file_bytes: int = 2 * 1024 * 1024
    max_files_per_project: int = 20_000
    max_projects: int = 250
    max_discovery_depth: int = 5
    chunk_characters: int = 1_600
    query_limit: int = 4
    check_limit: int = 8
    query_token_budget: int = 4_000
    compact_byte_budget: int = 4_000
    max_items_per_file: int = 2
    max_claims: int = 4
    long_chunk_characters: int = 4_000
    coverage_gap_limit: int = 20
