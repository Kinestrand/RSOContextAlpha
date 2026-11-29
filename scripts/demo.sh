#!/usr/bin/env sh
# Run the README quickstart end to end on examples/demo-project.
# Uses a throwaway copy of the project and a throwaway ledger; never your real one.
#   sh scripts/demo.sh                                              # rso-context on PATH
#   RSO="python3 -B -m rso_context" PYTHONPATH=src sh scripts/demo.sh   # from a checkout
set -eu

RSO="${RSO:-rso-context}"
AGENT="${AGENT:-demo-agent}"
PY=python3
"$PY" -c "" 2>/dev/null || PY=python   # Windows may have a python3 stub that doesn't run
REPO=$(cd "$(dirname "$0")/.." && pwd)
WORK=$(mktemp -d "${TMPDIR:-/tmp}/rso-demo.XXXXXX")
PROJECT="$WORK/demo-project"
export RSO_CONTEXT_HOME="$WORK/ledger"
cp -R "$REPO/examples/demo-project" "$PROJECT"
QUESTION="What frame rate is the final delivery?"

step() {
  printf '\n$ rso-context %s\n' "$*"
  # $RSO is split on purpose so "python3 -m rso_context" works.
  # shellcheck disable=SC2086
  $RSO "$@"
}

step register --agent "$AGENT" --path "$PROJECT"
step ingest --agent "$AGENT" --path "$PROJECT"
step query "$QUESTION" --agent "$AGENT" --path "$PROJECT"
step record-validation --text "Decision: deliver the final film at 24 fps." \
  --path "$PROJECT" --agent "$AGENT" --validator producer --result verified \
  --evidence "Approved in the October 14 review"
step query "$QUESTION" --agent "$AGENT" --path "$PROJECT"

printf '\n# The source changes: the decision becomes 25 fps. Re-ingest and ask again.\n'
"$PY" -c 'import sys,pathlib; p=pathlib.Path(sys.argv[1]); p.write_text(p.read_text(encoding="utf-8").replace("at 24 fps","at 25 fps"), encoding="utf-8")' "$PROJECT/DECISIONS.md"
step ingest --agent "$AGENT" --path "$PROJECT"
step query "$QUESTION" --agent "$AGENT" --path "$PROJECT"

printf '\nDemo copy and ledger: %s (safe to delete)\n' "$WORK"
