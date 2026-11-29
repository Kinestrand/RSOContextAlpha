# Reddit drafts (nothing posted)

[Unverified] Current subreddit rules could not be fetched. Read each sidebar and the pinned rules before posting. Reported but unconfirmed: r/LocalLLaMA limits self-promotion (about 10% of your activity) and expects you to disclose affiliation. Pick the flair each sidebar requires.

## r/LocalLLaMA

Title: A local, model-free ledger that tells your agent which project facts are only "observed" and which were actually approved

Body:

I wrote a small tool called RSO Context, and I'm sharing it here because it fits local setups: it makes no model calls, uses no embeddings and needs no network.

It indexes one project folder into SQLite (FTS5). When an agent asks a question over MCP, it gets a compact packet of source spans: file path, line range, content hash. Each claim is "observed" if the current file contains the sentence. It only becomes "verified" when a named validation is recorded. If you edit the file and re-ingest, the new sentence is observed again, so an old approval can't vouch for new text.

The core CLI uses only the Python standard library (Python 3.11+, Git). An optional stdio MCP adapter (`rso-context mcp`) works with any local agent that speaks MCP. Packets are about 4 KB. Install: `pip install rso-context`, or `pip install "rso-context[mcp]"` for the MCP adapter.

It's an alpha. I'm not claiming it makes a model smarter; I have no published numbers. The README has a two-minute demo using a throwaway ledger.

Repo (Apache-2.0): https://github.com/Kinestrand/RSOContextAlpha

Disclosure: I'm the author.

## r/ClaudeAI

Title: I built an MCP server that marks project facts as "observed" or "verified" (local, no model calls)

Body:

I'm the author of RSO Context, a local evidence ledger for agents working on a project folder. This post is about how it behaves over MCP.

The problem: a CLAUDE.md or AGENTS.md file is plain markdown. An agent reads "deliver at 24 fps" and can't tell whether anyone approved it or whether it's an old note. RSO returns the sentence with its file, line range and hash, marked "observed". If a person or a test suite is recorded as the validator, the same sentence comes back "verified", with the validator named. Edit the file to say 25 fps, re-ingest, and the new sentence is "observed" again.

Tools: rso_use, rso_query, rso_check, rso_expand, rso_explain, rso_resume, rso_validate. Setup: `pip install "rso-context[mcp]"`, then `rso-context mcp --setup --client all` writes host entries. Python 3.11+, Git, SQLite FTS5; the extra pins mcp==2.2.0.

Alpha, Apache-2.0. No benchmark numbers are published, and I don't claim a performance gain.

https://github.com/Kinestrand/RSOContextAlpha

Disclosure: I wrote it. This is not an Anthropic project.
