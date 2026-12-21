# Good first issues

Five small tasks, each checked against the code on November 29, 2026. Open an
issue before starting so two people don't take the same one.

1. **CI artifact name says 0.10.0.** `.github/workflows/build.yml` builds
   `outputs/RSOContextAlpha-0.10.0.zip` and uploads it under a `0.10.0` name,
   but the package version is 0.11.0. Update the three strings, or derive them
   from `rso_context.__version__`.

2. **Add help text to CLI options.** `rso-context use --help` and
   `rso-context query --help` list `--path`, `--agent` and `--limit` with no
   description. Add `help=` strings in `src/rso_context/cli.py`. No behavior
   change; run the test suite to confirm.

3. **Point QUICKSTART.md at the bundled sample project.** Section 5 builds a
   one-line `AGENTS.md` at run time. It could copy `examples/demo-project`
   instead, which has more to ask about. The release ZIP doesn't ship
   `examples/` yet, so the change also needs the folder in
   `RELEASE-FILES.txt` and a passing `tests/test_release_files.py`.

4. **Record the demo GIF.** Follow [demo-recording.md](demo-recording.md) on
   Linux or macOS, check it runs near 60 seconds with no personal paths, and
   attach the GIF to an issue. Note any step that didn't work as written; the
   `asciinema` and `agg` steps haven't been run yet.

5. **Move old release notes out of the README.** The README carries "What was
   new" sections back to 0.8.0, which push the documentation map far down the
   page. Keep the current version's notes and link to
   [CHANGELOG.md](../CHANGELOG.md) for the rest, after checking that
   CHANGELOG.md already holds each removed item.
