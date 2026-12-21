# Observed vs verified: what film pipelines know about agent memory

[Author]

An AI agent that reads your project notes cannot tell a decision someone approved from a line someone typed last Tuesday. Film pipelines have long handled a version of this problem, and their answer is cheap enough to copy.

## v012 is approved, not the shot

On a VFX show, a shot is never "approved." A specific version is: v012 of the comp, signed off by the supervisor. When the artist fixes an edge and publishes v013, the approval stays with v012. v013 goes back into review, even if the change was one pixel.

That rule has a reason. People remember "the shot was approved" and forget which version they approved. Tying the sign-off to an exact version removes the memory problem. Editorial applies the same discipline when it conforms a cut: it pulls the approved versions, not the latest ones. The asset management system keeps both on record, so anyone can ask which version is the approved one and who said so.

## The same problem in agent context

Project folders hold sentences like "Decision: deliver the final film at 24 fps." An agent can read that. It cannot tell whether the producer signed off, whether it was a draft, or whether someone has since changed it. When several agents repeat the same line, the repetition can feel like confirmation. It isn't.

RSO Context is a small local tool built around the film rule. The name comes from a research proposal; the application implements only an evidence-ledger subset of it, not the full architecture.

## How it works

RSO indexes a bounded project folder into SQLite. It does not copy file bodies. For each chunk it stores a pointer: file path, line range, content hash. When an agent asks a question, the answer is a compact packet (about 4 KB of JSON) with evidence spans and claims.

Every claim carries a trust state:

- **observed**: the current source contains the statement.
- **proposed**: an agent suggested it.
- **verified, disputed or superseded**: only after a named validation is recorded, with a validator and a result.

Retrieval frequency does not move a claim up this list. Neither does agreement between agents.

## The demo

The repository includes a made-up short film called Harbor Lights. The steps:

1. Register and ingest the project.
2. Ask "What frame rate is the final delivery?" The answer is "Decision: deliver the final film at 24 fps.", from DECISIONS.md lines 1 to 14, marked observed.
3. Record a validation: validator "producer", result "verified". The same query now returns the claim as verified, with the producer named.
4. Edit the file to say 25 fps and re-ingest. The new sentence comes back observed, with no validation attached.

Step 4 is v013. The producer approved the 24 fps sentence. Nobody approved the 25 fps sentence, and the ledger says so. The old record stays in history, but queries use current sources only.

## What it does not do

It does not make a model smarter; I publish no benchmark numbers and claim no performance gain. It does not decide what is true: a hash proves which text you have, not that the text is right. The ledger stores the validator name you give it and does not authenticate that person. It makes no model calls, uses no embeddings and has no cloud component, so it also does not paraphrase or summarize anything. Files stay the source of truth.

Other tools sit in nearby territory with different aims. Mem0 uses an LLM to extract memories. Cognee builds its own graph and vector memory. Letta agents edit their own memory blocks. CLAUDE.md and AGENTS.md files are plain markdown with no validation state. RSO can index those files; it adds the version and approval layer on top.

## Try it

Install it with `pip install rso-context`. It is Apache-2.0 and needs Python 3.11+ and Git. The README has a two-minute demo that uses a throwaway ledger, plus an optional MCP adapter (`rso-context mcp`) for agents.

https://github.com/Kinestrand/RSOContextAlpha

The film habit fits in one sentence: approve a version, then check which version you are holding.
