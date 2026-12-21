# Awesome list submissions (drafts, nothing submitted)

Checked 2026-11-29. Read each list's contributing guide again right before opening a PR; formats change.

## 1. punkpeye/awesome-mcp-servers

Process: fork, edit README, open a PR. Entries are alphabetical inside a category. The likely category is Knowledge & Memory.

Prerequisite: the list asks for a backlink to the server's Glama listing, noted in the PR description. RSO has no Glama listing yet. Create one first, or the PR will stall. [Unverified] what Glama needs to create a listing; check its submission page.

Legend used by the list: Python, local, Windows, macOS, Linux. Use the list's own icon set for these; copy the icons from neighboring entries.

Entry line (insert alphabetically):

```
- [Kinestrand/RSOContextAlpha](https://github.com/Kinestrand/RSOContextAlpha) 🐍 🏠 🪟 🍎 🐧 - Local evidence ledger over a project folder. Returns cited file spans (path, line range, hash) marked observed, and verified only after a named validation. No model calls, no embeddings.
```

PR title:

```
Add RSO Context (local evidence ledger for project files)
```

PR body:

```
Adds RSO Context Alpha under Knowledge & Memory.

What it is: a local SQLite/FTS5 ledger over a bounded project folder. Agents query it over a stdio MCP server (`rso-context mcp`) and get a compact packet of evidence spans with file path, line range and content hash. A statement is "observed" when the current file contains it. It becomes "verified" only when a named validator is recorded (rso_validate). Editing the file creates a new version that starts as observed again.

What it does not do: no model calls, no embeddings, no cloud. Files stay the source of truth.

Tools: rso_use, rso_query, rso_check, rso_expand, rso_explain, rso_resume, rso_validate.
Install: pip install "rso-context[mcp]"
License: Apache-2.0. Python 3.11+. Windows, macOS, Linux.
Repo: https://github.com/Kinestrand/RSOContextAlpha
Release: https://github.com/Kinestrand/RSOContextAlpha/releases/tag/v0.11.0
Glama listing: <PASTE LINK, required by the list>
```

## 2. TensorBlock/awesome-mcp-servers

Process: PR adding one bullet to the matching file under docs/, or use the "Add MCP server" issue form. Pick the category file that covers memory or knowledge; confirm the filename in the repo.

Entry line:

```
- [RSO Context](https://github.com/Kinestrand/RSOContextAlpha): Local evidence ledger over a project folder; returns cited file spans marked observed, or verified after a named validation. Install: `pip install "rso-context[mcp]"`, then `rso-context mcp --setup --client all`.
```

PR title:

```
Add RSO Context to <category>
```

PR body:

```
Adds one entry: RSO Context, a local stdio MCP server (Python 3.11+, Apache-2.0) that returns cited project-file evidence with trust states. No model calls and no cloud. Install: `pip install "rso-context[mcp]"`. Tools: rso_use, rso_query, rso_check, rso_expand, rso_explain, rso_resume, rso_validate.
Repo: https://github.com/Kinestrand/RSOContextAlpha
```

## Skipped or optional

- wong2/awesome-mcp-servers: takes no PRs. Submit at mcpservers.org/submit if wanted.
- appcypher/awesome-mcp-servers: stale since 2026-05; skip.
