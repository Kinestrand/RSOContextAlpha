"""Prototype: answer project-fact questions with and without RSO packets.

Deterministic and model-free. A scripted answerer (one regex per question)
reads either a snapshot of the project taken at session start ("snapshot" arm)
or RSO packets fetched at answer time ("rso" arm). Between the two moments the
project files are edited. Both arms use the same answerer, so the score
difference comes only from the context each arm was given.

    python bench/run_bench.py                  # rso-context on PATH
    python bench/run_bench.py --rso "python -B -m rso_context"   # from a checkout, with PYTHONPATH=src
    python bench/run_bench.py --answers my-answers.json          # score answers from a real agent
    python bench/run_bench.py --self-test

Uses a temporary copy of examples/demo-project and a temporary ledger.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SAMPLE = REPO / "examples" / "demo-project"
QUESTIONS = Path(__file__).resolve().parent / "questions.json"
AGENT = "bench-agent"


def answer(question: dict, passages: list[dict]) -> dict | None:
    """First passage line matching the question's pattern -> value and citation."""
    pattern = re.compile(question["pattern"])
    for passage in passages:
        for offset, line in enumerate(passage["text"].splitlines()):
            match = pattern.search(line)
            if match:
                return {"value": match.group(1), "path": passage["path"], "line": passage["line_start"] + offset}
    return None


def score(question: dict, given: dict | None, project: Path) -> dict:
    """correct: value matches the key. citation_holds: the cited line, read now,
    still says the answered value. stale_citation: it no longer does."""
    if not given:
        return {"id": question["id"], "answered": False, "correct": False, "citation_holds": False, "stale_citation": False}
    correct = given.get("value") == question["expected"]
    holds = False
    cited = project / given.get("path", "")
    if given.get("path") and cited.is_file():
        lines = cited.read_text(encoding="utf-8").splitlines()
        line = int(given.get("line", 0))
        if 1 <= line <= len(lines):
            match = re.search(question["pattern"], lines[line - 1])
            holds = bool(match) and match.group(1) == given.get("value")
    return {"id": question["id"], "answered": True, "correct": correct, "citation_holds": holds, "stale_citation": not holds}


def snapshot(project: Path) -> list[dict]:
    return [
        {"path": p.relative_to(project).as_posix(), "line_start": 1, "text": p.read_text(encoding="utf-8")}
        for p in sorted(project.rglob("*")) if p.is_file()
    ]


def rso(cmd: list[str], *args: str) -> dict:
    out = subprocess.run([*cmd, *args], check=True, capture_output=True, text=True, encoding="utf-8")
    return json.loads(out.stdout)


def rso_passages(cmd: list[str], project: Path, query: str) -> list[dict]:
    packet = rso(cmd, "query", query, "--agent", AGENT, "--path", str(project), "--byte-budget", "16000", "--no-cache")
    return [
        {"path": e["relative_path"], "line_start": e["line_start"], "text": e.get("text", "")}
        for e in packet.get("evidence", [])
        if not e.get("stale")
    ]


def apply_edits(project: Path, edits: list[dict]) -> None:
    for edit in edits:
        path = project / edit["path"]
        text = path.read_text(encoding="utf-8")
        if edit["old"] not in text:
            raise SystemExit(f"edit not applicable: {edit}")
        path.write_text(text.replace(edit["old"], edit["new"]), encoding="utf-8")


def summarize(rows: list[dict]) -> dict:
    return {
        "questions": len(rows),
        "correct": sum(r["correct"] for r in rows),
        "citation_holds": sum(r["citation_holds"] for r in rows),
        "stale_citations": sum(r["answered"] and r["stale_citation"] for r in rows),
        "unanswered": sum(not r["answered"] for r in rows),
    }


def run(cmd: list[str], answers_file: Path | None) -> dict:
    spec = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    work = Path(tempfile.mkdtemp(prefix="rso-bench-"))
    try:
        project = work / "demo-project"
        shutil.copytree(SAMPLE, project)
        os.environ["RSO_CONTEXT_HOME"] = str(work / "ledger")
        rso(cmd, "register", "--agent", AGENT, "--path", str(project))
        rso(cmd, "ingest", "--agent", AGENT, "--path", str(project))
        session_start = snapshot(project)          # what an agent read at the start
        apply_edits(project, spec["edits"])        # the project moves on
        rso(cmd, "ingest", "--agent", AGENT, "--path", str(project))
        arms: dict[str, list[dict]] = {"snapshot": [], "rso": []}
        for q in spec["questions"]:
            arms["snapshot"].append(score(q, answer(q, session_start), project))
            arms["rso"].append(score(q, answer(q, rso_passages(cmd, project, q["query"])), project))
        if answers_file:
            given = json.loads(answers_file.read_text(encoding="utf-8"))
            arms["external"] = [score(q, given.get(q["id"]), project) for q in spec["questions"]]
        return {
            "schema": "rso-bench-result/v1",
            "note": "Prototype. Scripted answerer, one tiny sample project. Not a measure of model or agent quality.",
            "summary": {arm: summarize(rows) for arm, rows in arms.items()},
            "rows": arms,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def self_test() -> None:
    q = {"id": "fps", "pattern": r"at (\d+) fps", "expected": "25"}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "D.md").write_text("x\nship at 25 fps\n", encoding="utf-8")
        assert answer(q, [{"path": "D.md", "line_start": 1, "text": "x\nship at 24 fps"}]) == {"value": "24", "path": "D.md", "line": 2}
        assert score(q, {"value": "25", "path": "D.md", "line": 2}, root)["citation_holds"]
        stale = score(q, {"value": "24", "path": "D.md", "line": 2}, root)
        assert not stale["correct"] and stale["stale_citation"]
        assert not score(q, None, root)["answered"]
        assert score(q, {"value": "25", "path": "missing.md", "line": 1}, root)["stale_citation"]
    print("self-test ok")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rso", default=os.environ.get("RSO", "rso-context"), help="command that runs rso-context")
    parser.add_argument("--answers", type=Path, help='JSON {"<question id>": {"value", "path", "line"}} to score as a third arm')
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    cmd = shlex.split(args.rso, posix=os.name != "nt")
    json.dump(run(cmd, args.answers), sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
