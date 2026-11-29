# MCP Registry submission notes (draft, nothing submitted)

## Blocker

The registry stores metadata only. It does not host code. The package named in server.json must already exist on a supported registry. RSO Context ships a release ZIP and a git checkout today, and neither can be listed. Until RSO publishes a PyPI package or an .mcpb bundle, there is nothing to register.

Two other items need Paul's confirmation before anything is published:

- Namespace. The name must be io.github.<GitHub login>/<name>. server.json assumes io.github.Kinestrand/rso-context. Use the exact login or org that authenticates with mcp-publisher.
- Package name. "rso-context" is a placeholder. [Unverified] that the name is free on PyPI. The current Python package layout has not been checked for PyPI packaging in this draft.

## Option A: PyPI

1. Check that the name "rso-context" is available on PyPI. Pick another name if it is taken, and update both server.json and the package metadata.
2. Build and publish the package to PyPI. The package must expose the `rso-context mcp` entry point. The MCP adapter pins mcp==2.2.0 in an isolated venv today, so confirm how a pip install handles that.
3. Add this line to the PyPI README (the long description), so the registry can verify ownership: `mcp-name: io.github.Kinestrand/rso-context`
4. Install the publisher CLI: `mcp-publisher` (see the registry's quickstart for the current install command).
5. From the folder holding server.json: `mcp-publisher login github`
6. `mcp-publisher validate`
7. `mcp-publisher publish`

The description field must stay at 100 characters or fewer. The one in server.json is under that limit.

## Option B: .mcpb bundle

Use this if a PyPI package is not wanted. Replace the packages entry with an mcpb package:

```json
{
  "registryType": "mcpb",
  "identifier": "https://github.com/Kinestrand/RSOContextAlpha/releases/download/v0.11.0/rso-context-0.11.0.mcpb",
  "fileSha256": "<sha256 of the .mcpb file>",
  "transport": { "type": "stdio" }
}
```

Requirements, as researched on 2026-11-29: the bundle is attached to a GitHub release, the URL contains "mcp", and fileSha256 matches the file. [Unverified] that an .mcpb bundle can carry the isolated-venv setup RSO's adapter needs; test before committing to this route. The filename above is a placeholder.

Then follow steps 4 to 7 from Option A (the mcp-name README line applies to PyPI only).

## After listing

Registry listing is a prerequisite for nothing else here, but the awesome-mcp-servers PR also asks for a Glama listing. See ../awesome-lists.md.
