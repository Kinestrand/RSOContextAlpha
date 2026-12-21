# Show HN draft (nothing submitted)

Rules checked (news.ycombinator.com/showhn.html): title starts with "Show HN:", people must be able to try it now without signup, and the author should be around to answer. Do not ask for votes.

## Title

Show HN: RSO Context, a local ledger that separates "observed" from "verified"

## URL

https://github.com/Kinestrand/RSOContextAlpha

## Body (first comment)

I built a small local tool that gives coding agents cited answers about a project folder. Each answer is a source span with file path, line range and content hash, plus a trust state. "Observed" means the current file contains the sentence. "Verified" exists only after someone records a named validation. If you edit the sentence and re-ingest, the new text is observed again; the old approval does not carry over.

It borrows the habit from film pipelines, where an approval belongs to one version of a shot, not to the shot in general.

There are no model calls, no embeddings and no cloud. The core CLI uses only the Python standard library plus SQLite FTS5. An optional stdio MCP adapter exposes the same functions to any MCP client.

Install with `pip install rso-context`. To try it in two minutes, the README has a demo project and a script that registers, ingests, queries, validates, edits and re-ingests, using a throwaway ledger. It needs Python 3.11+ and Git.

It is an alpha. I make no claim that it improves agent accuracy; no benchmark numbers are published.

## Likely questions

**Is this RAG?** No. Retrieval is full-text search over file chunks. The ledger stores pointers (path, line range, hash) and re-reads the files. No embeddings.

**Does "verified" mean true?** No. It means a named validator recorded a result for that exact sentence. The ledger stores the name you supply; it does not authenticate the validator.

**What stops an agent from marking its own claims verified?** Nothing in the ledger enforces it. The agent instructions (SKILL.md) say to record a validation only when the named validator or the user supplies that decision, and every validation stores both the validator and the agent that recorded it, so a self-approval is visible on the record.

**How is it different from CLAUDE.md or AGENTS.md?** Those are plain markdown with no validation state. RSO can index them as sources and add spans, hashes and trust states.

**Compared with Mem0, Cognee, Letta?** Different goal. Mem0 uses an LLM for extraction (github.com/mem0ai/mem0). Cognee builds its own graph and vector memory (docs.cognee.ai/core-concepts/overview). Letta agents edit their own memory blocks (docs.letta.com/guides/agents/memory). RSO keeps files as the source of truth and stores only pointers.

**Does it make agents better?** [Unverified] and not claimed. A benchmark prototype exists in the repo; no numbers are published.

**Why "Recursive Semantic Octree"?** The name comes from a research proposal. This application implements only an evidence-ledger subset of it, not the full architecture.

**License and platforms?** Apache-2.0. Windows, macOS, Linux.
