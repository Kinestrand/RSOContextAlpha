# Stale-citation benchmark (prototype)

This harness asks six fact questions about the bundled sample project
(`examples/demo-project`) after the project has changed, and scores each answer
for the right value and for a citation that still holds. It is deterministic
and calls no model. Results are for review only; none are published in the
README.

The multi-agent trial design in [`benchmarks/`](../benchmarks/README.md) is a
separate, larger plan. This prototype is the small scripted piece.

## What it does

1. Copies the sample project to a temp folder and ingests it into a temp ledger.
2. Takes a snapshot of every file. This stands for what an agent read at the
   start of a session.
3. Applies the edits in [`questions.json`](questions.json): the delivery frame
   rate moves from 24 to 25 fps and the resolution from 1920x1080 to
   3840x2160. Four facts stay the same.
4. Re-ingests, then answers each question twice with the same scripted
   answerer (one regex per question, first match wins):
   - `snapshot` arm: reads the session-start snapshot.
   - `rso` arm: reads the evidence in an RSO packet fetched at answer time.
5. Scores every answer against the key and against the files as they are now.

| Field | Meaning |
| --- | --- |
| `correct` | The value matches the answer key. |
| `citation_holds` | The cited file and line, read now, still state the answered value. |
| `stale_citations` | Answered, but the cited line no longer says that. |
| `unanswered` | No passage matched. |

## Run it

```sh
python bench/run_bench.py --self-test            # checks the scorer
python bench/run_bench.py                        # rso-context on PATH
PYTHONPATH=src python bench/run_bench.py --rso "python -B -m rso_context"   # from a checkout
```

To score a real agent, ask it the six `query` strings from `questions.json`
on a copy of the project after the edits, write its answers as
`{"fps": {"value": "25", "path": "DECISIONS.md", "line": 3}, ...}`, and pass
`--answers answers.json`. The answers appear as a third arm, `external`.

## What it does not prove

- The snapshot arm can't see the edits, so it is built to produce stale
  citations on the changed facts. A run shows that the harness and scorer
  work and that RSO packets carry current lines. It doesn't show how often
  real agents hold stale context.
- The answerer is a regex, not a model. It says nothing about whether a model
  reads packets well, ignores them, or would have re-read the files anyway.
- One small project, six questions, two kinds of edit. There's no paraphrase,
  no conflicting sources and no retrieval miss in the set, so it can't measure
  recall.
- It doesn't measure tokens, time or cost.
- The `external` arm needs someone to collect answers by hand; the harness
  doesn't run an agent.
