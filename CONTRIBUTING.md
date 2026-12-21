# Contributing

Bug reports, documentation fixes and small pull requests are welcome. For a
larger change, open an issue first so the scope can be agreed before you write
code. [docs/good-first-issues.md](docs/good-first-issues.md) lists small tasks
to start with.

## Set up

You need Python 3.11+ and Git. The core CLI has no third-party dependencies.

```sh
git clone https://github.com/Kinestrand/RSOContextAlpha.git
cd RSOContextAlpha
PYTHONPATH=src python3 -B -m unittest discover -s tests -v
```

PowerShell:

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
python -B -m unittest discover -s tests -v
```

Try your change on the sample project with a throwaway ledger:

```sh
RSO="python3 -B -m rso_context" PYTHONPATH=src sh scripts/demo.sh
```

[DEVELOPMENT.md](DEVELOPMENT.md) covers release builds and the optional MCP runtime.

## Rules for changes

- Tests use temporary folders and databases. Never point a test or a manual
  experiment at your own ledger; use `--db <scratch-path>` or `RSO_CONTEXT_HOME`.
- Never commit a ledger (`*.sqlite3`), credentials, local MCP configuration or
  indexed project data.
- RSO stays model-free and local: no provider APIs, embeddings, HTTP hosting,
  daemons or cloud storage. [AGENTS.md](AGENTS.md) records these decisions;
  changing one needs an issue and a new decision there first.
- Trust states keep their meaning. `observed` means a current source contains
  the statement; `verified`, `disputed` and `superseded` need a named
  validation. A change must not let retrieval frequency or agent agreement
  promote a claim.
- Code maps such as Graft stay separate tools and are never ingested.
- Documentation uses plain American English. Mark anything you couldn't test
  as unverified.

## Pull requests

- Keep each pull request to one change, with tests for new behavior.
- Run the full test suite on your platform and say which one in the PR.
- CI runs the tests, the quickstart demo and the benchmark self-test on
  Windows, Ubuntu and macOS.

By contributing, you agree that your contribution is licensed under the
Apache License, Version 2.0, the same license as the project.
