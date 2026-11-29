# Talk abstract (draft, nothing submitted)

Suited to a local AI meetup, or a SIGGRAPH Birds of a Feather on pipeline provenance.

## Title

Approved on v012: borrowing film pipeline provenance for AI agent memory

## Abstract

Visual effects teams never say a shot is approved. They say v012 is approved, and v013 starts over. AI agents that read project notes have no such habit: a stale line and a signed-off decision look the same. This talk shows a small local tool, RSO Context, that applies the film pipeline rule to agent context. Every answer points at source lines with a content hash, and each claim is marked observed until a named person or check validates that exact sentence. Edit the file and the approval does not follow. The session runs a live demo on a made-up short film, covers the design (SQLite, no model calls, no embeddings, optional MCP adapter, `pip install rso-context`), and states plainly what the tool does not do, including that no performance gain is claimed.

## Three takeaways

1. An approval should attach to a specific version of a statement, never to a topic.
2. Retrieval frequency and agent agreement are not validation; a named validator is.
3. A local ledger of pointers and hashes can give agents provenance without models or embeddings.
