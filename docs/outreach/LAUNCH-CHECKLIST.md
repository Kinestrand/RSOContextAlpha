# Launch checklist

Do these in order. Each step says who does it and how to tell it worked.
"Agent" means a coding agent working in this repository; anything that signs
in to an outside account, publishes or posts is Paul's.

| # | Step | Who | How to verify |
| --- | --- | --- | --- |
| 1 | Merge PR #27 (outreach), then the pypi-packaging PR, into `main`. | Paul | Both PRs show Merged; the CI run on `main` is green on Windows, Ubuntu and macOS. |
| 2 | Bump the version to 0.11.1. The v0.11.0 tag already exists, and the publish workflow refuses a tag that doesn't match `__version__`. Follow the version list in DEVELOPMENT.md (`src/rso_context/__init__.py`, the guard and prefix in `build_release.py`, tests, versioned docs, CHANGELOG, the CI artifact name, `server.json`). Open it as a PR. | Agent | Full test suite passes; `python -c "import rso_context; print(rso_context.__version__)"` prints `0.11.1`; Paul merges the PR. |
| 3 | Configure Trusted Publishing on PyPI. Sign in at pypi.org, open Publishing, and add a pending publisher: project `rso-context`, owner `Kinestrand`, repository `RSOContextAlpha`, workflow `publish.yml`, environment `pypi`. In GitHub, create the `pypi` environment under Settings > Environments; add Paul as a required reviewer so every upload waits for his approval, because any pushed `v*` tag starts the workflow. | Paul | PyPI lists the pending publisher; GitHub lists the `pypi` environment with Paul as required reviewer. |
| 4 | Tag the merged commit and push the tag: `git tag v0.11.1` then `git push origin v0.11.1`. Then create the GitHub Release from the tag, as DEVELOPMENT.md describes for the ZIP. | Paul | The "Publish to PyPI" run is green; https://pypi.org/project/rso-context/ shows 0.11.1. |
| 5 | Confirm `pip install` works from PyPI in a fresh environment: `python3 -m venv /tmp/rso-check && /tmp/rso-check/bin/pip install rso-context && /tmp/rso-check/bin/rso-context doctor`, then repeat with `"rso-context[mcp]"`. Run the README quickstart. | Agent or Paul | `--version` prints 0.11.1; `doctor` reports `"ready": true`; with the extra, `doctor` shows the current interpreter's `mcp_version` as `2.2.0`. |
| 6 | Record the demo GIF with [docs/demo-recording.md](../demo-recording.md) on Linux or macOS. | Agent (Paul reviews) | The GIF runs about 60 seconds and shows observed, then verified, then observed after the edit; no user or machine name appears in any frame. |
| 7 | Submit to the MCP Registry: update `version` in `mcp-registry/server.json`, then `mcp-publisher login github`, `validate`, `publish` ([mcp-registry/NOTES.md](mcp-registry/NOTES.md)). | Paul | The registry API returns `io.github.Kinestrand/rso-context`. |
| 8 | Create a Glama listing for the repository; the punkpeye list requires a link to it. | Paul | The listing page loads; copy its URL into the punkpeye PR text. |
| 9 | Open the awesome-list PRs from [awesome-lists.md](awesome-lists.md): punkpeye (with the Glama link) and TensorBlock. Reread each list's contributing guide first. | Paul | Both PRs are open; respond to maintainer comments. |
| 10 | Swap the GitHub topics under About. The repo uses 19 of 20, all agent-host names. Drop `antigravity-ai`, `antigravity-ide`, `antigravity-skill`, `antigravity-tools`, `claude-code-plugin`, `claude-code-skill`, `claude-plugin`, `claude-skills`, `codex-app`, `codex-desktop`, `codex-plugin`, `codex-skill`, `codex-skills`, `qwen`, `qwen3`. Keep `claude-code`, `codex`, `antigravity`, `qwen-code`. Add `mcp`, `mcp-server`, `agent-memory`, `sqlite`, `provenance`, `llm-tools`, `local-first`. | Paul | The repo page shows 11 topics. |
| 11 | Post Show HN from [show-hn.md](show-hn.md) and stay to answer questions. | Paul | The post is live; reply to comments the same day. |
| 12 | Post to r/LocalLLaMA and r/ClaudeAI from [reddit.md](reddit.md), a few days apart, after reading each sidebar and pinned rules. | Paul | Each post stays up and carries the flair the sidebar requires. |
| 13 | Publish the blog post from [blog-observed-vs-verified.md](blog-observed-vs-verified.md) with your byline, and add the GIF. | Paul | The post is live; its links resolve. |

## Still unverified

- The `asciinema` and `agg` steps in docs/demo-recording.md have not been run.
- Each subreddit's current self-promotion rules and required flair; Reddit blocked fetching.
- Whether Letta uses embeddings by default (the comparison table says [Unverified]).
- Installing `rso-context[mcp]` from PyPI, and running `rso-context mcp` from a pip install. The local check installed only the base wheel, so no packages were downloaded.
- What Glama needs before it creates a listing.
- Whether `actions/download-artifact` v8 reads the artifact uploaded by `upload-artifact` v7 in publish.yml; the workflow has never run.
- The registry search URL in mcp-registry/NOTES.md.
- The PyPI name `rso-context` was free on 2026-11-29 but isn't reserved until the first upload.
- On PyPI the README renders with links relative to the repository, which won't resolve there; the quickstart and GitHub links are absolute and will.
