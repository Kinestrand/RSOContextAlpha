# MCP Registry submission notes (draft, nothing submitted)

The registry stores metadata only, so the PyPI package must be live before
submitting. `server.json` in this folder points at the PyPI package
`rso-context`. The registry checks ownership by looking for this line in the
package's PyPI description, which is the README:

```
<!-- mcp-name: io.github.Kinestrand/rso-context -->
```

The README carries that line from the pypi-packaging branch onward.

## Before submitting

- The PyPI name `rso-context` was free on 2026-11-29 (the PyPI JSON API returned
  404). It is only reserved once the first upload succeeds.
- The registry name must be `io.github.<login>/<name>`, where `<login>` is the
  GitHub account or organization that signs in to `mcp-publisher`. This draft
  assumes `Kinestrand`. Change both `server.json` and the README line if Paul
  signs in as a different account.
- Set `version` in `server.json` (top level and in `packages`) to the version
  actually on PyPI. It says `0.11.0` now; the first PyPI release will probably
  be `0.11.1`.

## Submit (Paul)

1. Confirm the package page exists: https://pypi.org/project/rso-context/ and
   that its description shows the README (the `mcp-name` comment is hidden
   when rendered; check the raw description or the sdist README).
2. Install the publisher CLI from the registry's release page or with
   `brew install mcp-publisher`. Instructions:
   https://github.com/modelcontextprotocol/registry/blob/main/docs/modelcontextprotocol-io/quickstart.mdx
3. From this folder:

   ```sh
   mcp-publisher login github
   mcp-publisher validate
   mcp-publisher publish
   ```

   `login github` opens a device-code sign-in in the browser.
4. Verify the listing:
   `curl "https://registry.modelcontextprotocol.io/v0/servers?search=io.github.Kinestrand/rso-context"`
   should return the entry. [Unverified] that this exact search URL is current;
   the registry docs list the API.

## Notes

- The description must be 100 characters or fewer; the one in `server.json` is.
- Schema: `https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json`,
  the latest dated release in the registry changelog on 2026-11-29.
- An `.mcpb` bundle is the other supported route for a project without a
  package registry. It isn't needed once PyPI is live.
