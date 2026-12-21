"""Tests for the 2026-12-21 RSO improvements (identity, filters, lean graph,
auto-prune, contentless FTS, claim sources, ranking, triage, decisions, PDF,
cross-project inbox/pending, doctor warnings)."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import HTTPServer
from pathlib import Path
from unittest.mock import patch

from rso_context import admin
from rso_context import identity
from rso_context.audit import pending_validations, propose_claim, record_validation
from rso_context.config import is_sensitive_path
from rso_context.db import Database, chunk_fts_is_contentless
from rso_context.decisions import record_decision, slugify
from rso_context.identity import GitIdentityUnavailable, inspect_project, register_project
from rso_context.ingest import ingest_project, is_claim_source, pdf_extractor_available
from rso_context.prune import plan_orphans
from rso_context.query import path_authority_tier, query_context


def git(path: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(path), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
        check=True, capture_output=True,
    )


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = Database(self.root / "ledger.sqlite3")
        self.ws = self.root / "project"
        self.ws.mkdir()

    def write(self, relative: str, text: str) -> Path:
        target = self.ws / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def rows(self, sql: str, params: tuple = ()):
        with self.db.connect() as connection:
            return connection.execute(sql, params).fetchall()


# 1. identity -----------------------------------------------------------------

class IdentityTests(Base):
    def test_git_results_are_cached_until_git_metadata_changes(self):
        git(self.ws, "init")
        git(self.ws, "add", "-A")
        identity._GIT_CACHE.clear()
        calls = []
        real = identity._git_result_uncached

        def counting(path, *args, **kwargs):
            calls.append(args)
            return real(path, *args, **kwargs)

        with patch.object(identity, "_git_result_uncached", side_effect=counting):
            first = inspect_project(self.ws)
            after_first = len(calls)
            second = inspect_project(self.ws)
            self.assertEqual(len(calls), after_first, "second inspection should use the cache")
            self.assertEqual(first.canonical_key, second.canonical_key)
            (self.ws / ".git" / "config").write_text(
                (self.ws / ".git" / "config").read_text() + "\n# changed\n", encoding="utf-8"
            )
            inspect_project(self.ws)
            self.assertGreater(len(calls), after_first, "metadata change invalidates the cache")

    @unittest.skipIf(os.name == "nt", "uses a POSIX shell script as a fake slow git")
    def test_timeout_kills_process_without_waiting_for_pipes(self):
        marker = self.root / "slow-git"
        marker.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        marker.chmod(0o755)
        started = time.monotonic()
        with patch.object(identity, "git_executable", return_value=str(marker)):
            value, status, _ = identity._git_result_uncached(self.ws, "rev-parse", timeout=0.5)
        self.assertIsNone(value)
        self.assertEqual(status, "timeout")
        self.assertLess(time.monotonic() - started, 5)

    def test_git_failure_with_git_metadata_does_not_create_directory_duplicate(self):
        git(self.ws, "init")
        self.write("AGENTS.md", "Decision: keep one project.\n")
        git(self.ws, "add", "-A")
        original = register_project(self.db, self.ws, agent="a")["project"]["id"]
        identity._GIT_CACHE.clear()
        with patch.object(identity, "_git_result", return_value=(None, "timeout", "")):
            again = register_project(self.db, self.ws, agent="b")
        self.assertEqual(again["project"]["id"], original)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM projects")[0][0], 1)

    def test_git_failure_on_unregistered_repo_raises_instead_of_directory_project(self):
        git(self.ws, "init")
        identity._GIT_CACHE.clear()
        with patch.object(identity, "_git_result", return_value=(None, "failed", "dubious ownership")):
            with self.assertRaises(GitIdentityUnavailable):
                register_project(self.db, self.ws, agent="a")
        self.db.initialize()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM projects")[0][0], 0)

    def test_plain_folder_without_git_still_registers_as_directory(self):
        self.write("AGENTS.md", "Decision: plain folder.\n")
        self.assertEqual(register_project(self.db, self.ws)["project"]["kind"], "directory")


# 2. sensitive names ----------------------------------------------------------

class SensitiveNameTests(unittest.TestCase):
    def test_docs_and_code_with_auth_or_token_in_name_are_indexed(self):
        for name in ("auth.py", "auth-policy.md", "token_budget.py", "tokens.css", "design-tokens.ts",
                     "oauth.md", "tokenizer.js", "auth.tsx", "tokens.jsx", "readme-tokens.rst", "token.txt"):
            with self.subTest(name=name):
                self.assertFalse(is_sensitive_path(Path(name)))

    def test_real_secret_files_stay_excluded(self):
        for name in (".env", ".env.production", "credentials.json", "secrets.json", "token.json",
                     "auth.json", "client_secret.json", "my-password.txt", "server.key", "cert.pem",
                     "store.p12", "store.pfx", "keystore.jks", "api_key.txt", "tokens.json",
                     "auth.yaml", "refresh_token.txt", "db-credentials.md", "secret-notes.md"):
            with self.subTest(name=name):
                self.assertTrue(is_sensitive_path(Path(name)))

    def test_ingest_indexes_auth_policy_doc(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "p"
            ws.mkdir()
            (ws / "auth-policy.md").write_text("Decision: auth tokens must rotate weekly.\n", encoding="utf-8")
            (ws / "credentials.json").write_text("{}", encoding="utf-8")
            db = Database(root / "db.sqlite3")
            ingest_project(db, ws)
            with db.connect() as connection:
                paths = {row[0] for row in connection.execute("SELECT relative_path FROM sources")}
            self.assertIn("auth-policy.md", paths)
            self.assertNotIn("credentials.json", paths)


# 3. lean graph ---------------------------------------------------------------

class LeanGraphTests(Base):
    def test_default_ingest_writes_no_contains_or_symbol_graph(self):
        self.write("AGENTS.md", "# Rules\n\nDecision: agents must read this file.\n")
        self.write("app.py", "def compute_total(x):\n    return x\n\nclass Widget:\n    pass\n")
        ingest_project(self.db, self.ws)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM edges")[0][0], 0)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM nodes")[0][0], 0)
        # Claims from docs are still recorded.
        self.assertGreater(self.rows("SELECT COUNT(*) FROM claims")[0][0], 0)

    def test_with_graph_restores_graph_rows(self):
        self.write("app.py", "def compute_total(x):\n    return x\n")
        ingest_project(self.db, self.ws, with_graph=True)
        predicates = {row[0] for row in self.rows("SELECT DISTINCT predicate FROM edges")}
        self.assertIn("contains", predicates)
        self.assertIn("declares", predicates)


# 4. auto-prune and contentless FTS --------------------------------------------

class AutoPruneTests(Base):
    def superseded(self) -> int:
        return int(plan_orphans(self.db)["superseded_chunks"])

    def test_update_prunes_unprotected_superseded_chunks(self):
        note = self.write("notes.md", "Decision: gadgets should be round.\n")
        ingest_project(self.db, self.ws)
        note.write_text("Decision: gadgets should be square.\n", encoding="utf-8")
        result = ingest_project(self.db, self.ws)
        self.assertGreaterEqual(result["counters"]["superseded_chunks_pruned"], 1)
        self.assertEqual(self.superseded(), 0)
        self.assertEqual(query_context(self.db, "gadgets square", path=self.ws)["requirements"][0]["status"], "evidence_found")

    def test_validated_evidence_is_kept(self):
        policy = self.write("policy.md", "Decision: widgets must be blue.\n")
        ingest_project(self.db, self.ws)
        claim = self.rows("SELECT id FROM claims WHERE display_text LIKE '%blue%'")[0][0]
        record_validation(self.db, claim, validator="Paul", result="verified")
        policy.write_text("Decision: widgets must be pink.\n", encoding="utf-8")
        ingest_project(self.db, self.ws)
        self.assertGreater(self.superseded(), 0)
        self.assertEqual(plan_orphans(self.db)["prunable_chunks"], 0)
        self.assertIsNotNone(self.rows("SELECT 1 FROM claims WHERE id=?", (claim,))[0])

    def test_returning_to_earlier_content_restores_search(self):
        note = self.write("notes.md", "Decision: gadgets should be round.\n")
        ingest_project(self.db, self.ws)
        note.write_text("Decision: gadgets should be square.\n", encoding="utf-8")
        ingest_project(self.db, self.ws)
        note.write_text("Decision: gadgets should be round.\n", encoding="utf-8")
        ingest_project(self.db, self.ws)
        packet = query_context(self.db, "gadgets round", path=self.ws)
        self.assertEqual(packet["requirements"][0]["status"], "evidence_found")
        self.assertTrue(packet["evidence"])


class ContentlessFtsTests(Base):
    def test_new_ledger_uses_contentless_fts_without_text_copy(self):
        self.write("AGENTS.md", "Decision: unique-contentless-token must be indexed.\n")
        ingest_project(self.db, self.ws)
        with self.db.connect() as connection:
            self.assertTrue(chunk_fts_is_contentless(connection))
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
        self.assertNotIn("chunk_fts_content", tables)
        packet = query_context(self.db, "unique-contentless-token", path=self.ws)
        self.assertEqual(packet["requirements"][0]["status"], "evidence_found")

    def test_existing_content_storing_ledger_is_left_alone(self):
        self.write("AGENTS.md", "Decision: legacy ledger keeps its index.\n")
        with patch("rso_context.db.contentless_fts_supported", return_value=False):
            ingest_project(self.db, self.ws)
        with self.db.connect() as connection:
            self.assertFalse(chunk_fts_is_contentless(connection))
            stored = connection.execute("SELECT COUNT(*) FROM chunk_fts WHERE text <> ''").fetchone()[0]
        self.assertGreater(stored, 0)
        self.db.initialize()
        with self.db.connect() as connection:
            self.assertFalse(chunk_fts_is_contentless(connection))
        packet = query_context(self.db, "legacy ledger", path=self.ws)
        self.assertEqual(packet["requirements"][0]["status"], "evidence_found")

    def test_rename_keeps_search_on_contentless_index(self):
        note = self.write("old-name.md", "Decision: rename-token must stay searchable.\n")
        ingest_project(self.db, self.ws)
        note.rename(self.ws / "new-name.md")
        ingest_project(self.db, self.ws)
        packet = query_context(self.db, "rename-token", path=self.ws)
        self.assertEqual(packet["evidence"][0]["relative_path"], "new-name.md")
        paths = {row[0] for row in self.rows("SELECT path FROM chunk_fts")}
        self.assertNotIn("old-name.md", paths)


# 5. claim sources ------------------------------------------------------------

class ClaimSourceTests(Base):
    def test_is_claim_source(self):
        for path in ("AGENTS.md", "README.md", "docs/rules.md", "docs/decisions/2026-12-21-x.md",
                     "notes.txt", "spec.rst", "CLAUDE.md"):
            self.assertTrue(is_claim_source(path), path)
        for path in ("app.py", "src/index.ts", "config.json", "tests/test_rules.md",
                     "fixtures/policy.md", "test_policy.md", "data.yaml"):
            self.assertFalse(is_claim_source(path), path)

    def test_code_and_json_do_not_create_claims(self):
        self.write("AGENTS.md", "Decision: docs must be the source of claims.\n")
        self.write("app.py", "def f():\n    raise ValueError('value is required and must not be empty')\n")
        self.write("config.json", '{"required": "this field must be present in every request"}\n')
        ingest_project(self.db, self.ws)
        texts = [row[0] for row in self.rows("SELECT display_text FROM claims")]
        self.assertTrue(any("source of claims" in text for text in texts))
        self.assertFalse(any("must not be empty" in text for text in texts))
        self.assertFalse(any("every request" in text for text in texts))


# 6. ranking ------------------------------------------------------------------

class RankingTests(Base):
    def test_tiers(self):
        self.assertEqual(path_authority_tier("AGENTS.md"), "top")
        self.assertEqual(path_authority_tier("docs/design.md"), "top")
        self.assertEqual(path_authority_tier("src/app.py"), "normal")
        self.assertEqual(path_authority_tier("CHANGELOG.md"), "changelog")
        self.assertEqual(path_authority_tier("tests/test_app.py"), "low")
        self.assertEqual(path_authority_tier("fixtures/sample.md"), "low")

    def test_policy_doc_ranks_above_test_fixture(self):
        line = "The render queue uses priority scheduling for frames.\n"
        self.write("tests/fixtures/queue.md", line)
        self.write("docs/queue.md", line)
        ingest_project(self.db, self.ws)
        packet = query_context(self.db, "render queue priority scheduling", path=self.ws, limit=4)
        paths = [item["relative_path"] for item in packet["evidence"]]
        self.assertIn("docs/queue.md", paths)
        if "tests/fixtures/queue.md" in paths:
            self.assertLess(paths.index("docs/queue.md"), paths.index("tests/fixtures/queue.md"))

    def test_test_fixture_conflict_ignored_unless_query_asks_about_tests(self):
        self.write("policy.md", "Decision: widgets must be blue.\n")
        self.write("tests/fixtures/colors.md", "Decision: widgets must not be blue.\n")
        ingest_project(self.db, self.ws)
        packet = query_context(self.db, "widgets blue", path=self.ws, limit=6)
        self.assertNotEqual(packet["requirements"][0]["status"], "disagreement")
        asked = query_context(self.db, "widgets blue in tests", path=self.ws, limit=6)
        self.assertEqual(asked["requirements"][0]["status"], "disagreement")

    def test_real_conflict_between_docs_is_still_reported(self):
        self.write("policy.md", "Decision: widgets must be blue.\n")
        self.write("docs/colors.md", "Decision: widgets must not be blue.\n")
        ingest_project(self.db, self.ws)
        packet = query_context(self.db, "widgets blue", path=self.ws, limit=6)
        self.assertEqual(packet["requirements"][0]["status"], "disagreement")


# 7. triage UI and MCP propose ------------------------------------------------

class TriageTests(Base):
    def start(self):
        self.write("AGENTS.md", "Decision: widgets must be blue.\n")
        ingest_project(self.db, self.ws)
        self.claim = propose_claim(self.db, "Prefer dark mode in the editor.", agent="codex", path=self.ws)["claim"]["id"]
        self.token = "triage-token"
        handler = type("H", (admin.AdminHandler,), {
            "database": self.db, "csrf_token": self.token, "validator_default": "",
        })
        self.server = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def request(self, path, data=None, headers=None):
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(self.base + path, data=body, headers=headers or {})
        try:
            response = urllib.request.urlopen(req)
            return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, ""

    def test_triage_page_lists_proposed_claims_with_actions(self):
        self.start()
        status, page = self.request("/triage")
        self.assertEqual(status, 200)
        self.assertIn("Prefer dark mode", page)
        for label in ("Verified", "Disputed", "Superseded"):
            self.assertIn(label, page)
        self.assertIn(self.token, page)

    def test_validation_requires_csrf_localhost_and_validator(self):
        self.start()
        form = {"claim_id": self.claim, "result": "verified", "validator": "Paul"}
        self.assertEqual(self.request("/triage/validate", form)[0], 403)
        self.assertEqual(self.request("/triage/validate", {**form, "csrf": "wrong"})[0], 403)
        self.assertEqual(self.request("/triage/validate", {**form, "csrf": self.token, "validator": ""})[0], 400)
        self.assertEqual(
            self.request("/triage/validate", {**form, "csrf": self.token}, {"Origin": "http://evil.example"})[0], 403
        )
        self.assertEqual(self.request("/triage", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM validations")[0][0], 0)

    def test_one_click_records_named_validation(self):
        self.start()
        status, _ = self.request(
            "/triage/validate",
            {"csrf": self.token, "claim_id": self.claim, "result": "disputed", "validator": "Paul"},
        )
        self.assertEqual(status, 200)  # urllib follows the 303 back to /triage
        row = self.rows("SELECT validator, result FROM validations WHERE claim_id=?", (self.claim,))[0]
        self.assertEqual(tuple(row), ("Paul", "disputed"))
        self.assertEqual(self.rows("SELECT trust_state FROM claims WHERE id=?", (self.claim,))[0][0], "disputed")

    def test_other_posts_stay_read_only(self):
        self.start()
        self.assertEqual(self.request("/", {"x": "1"})[0], 405)


class McpProposeTests(unittest.TestCase):
    def test_contract_lists_rso_propose(self):
        from rso_context.mcp_contract import TOOL_NAMES

        self.assertIn("rso_propose", TOOL_NAMES)

    def test_propose_claim_is_proposed_not_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "p"
            ws.mkdir()
            (ws / "AGENTS.md").write_text("Decision: base rule.\n", encoding="utf-8")
            db = Database(root / "db.sqlite3")
            ingest_project(db, ws)
            result = propose_claim(db, "Agents should propose through MCP.", agent="codex", path=ws)
            self.assertEqual(result["claim"]["trust_state"], "proposed")


# 8. decision records ---------------------------------------------------------

class DecisionTests(Base):
    def test_record_decision_writes_dated_attributed_markdown(self):
        result = record_decision(
            self.ws, title="Keep Graft separate", decision="RSO and Graft must stay separate engines.",
            author="Paul", source="Relay #7543", day="2026-12-21",
        )
        target = self.ws / "docs" / "decisions" / "2026-12-21-keep-graft-separate.md"
        self.assertEqual(Path(result["path"]).resolve(), target.resolve())
        text = target.read_text(encoding="utf-8")
        self.assertIn("- Author: Paul", text)
        self.assertIn("- Source: Relay #7543", text)
        self.assertIn("Decision: RSO and Graft must stay separate engines.", text)
        second = record_decision(self.ws, title="Keep Graft separate", decision="Again.", author="Paul", day="2026-12-21")
        self.assertTrue(str(second["path"]).endswith("-2.md"))

    def test_record_decision_can_ingest(self):
        self.write("AGENTS.md", "Decision: base rule.\n")
        ingest_project(self.db, self.ws)
        result = record_decision(
            self.ws, title="Cache identity", decision="Identity lookups should cache Git results.",
            author="Paul", ingest=True, database=self.db,
        )
        self.assertTrue(result["ingested"])

    def test_slug_and_validation(self):
        self.assertEqual(slugify("Hello, World!"), "hello-world")
        with self.assertRaises(ValueError):
            record_decision(self.ws, title="", decision="x", author="Paul")

    def test_cli_record_decision(self):
        from rso_context.cli import main

        code = main([
            "--db", str(self.db.path), "record-decision", "--path", str(self.ws),
            "--title", "CLI decision", "--decision", "Use the CLI.", "--author", "Paul",
        ])
        self.assertEqual(code, 0)
        self.assertEqual(len(list((self.ws / "docs" / "decisions").glob("*-cli-decision.md"))), 1)


# 9. PDF ----------------------------------------------------------------------

def make_pdf(path: Path, text: str) -> None:
    stream = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))


@unittest.skipUnless(pdf_extractor_available(), "needs pdftotext or pypdf")
class PdfTests(Base):
    def test_pdf_text_is_ingested_and_quoted_as_extracted_lines(self):
        make_pdf(self.ws / "spec.pdf", "Decision: pdf-unique-token must be searchable.")
        ingest_project(self.db, self.ws)
        row = self.rows("SELECT media_type FROM sources WHERE relative_path='spec.pdf'")
        self.assertEqual(row[0][0], "application/pdf")
        packet = query_context(self.db, "pdf-unique-token", path=self.ws)
        self.assertTrue(packet["evidence"])
        self.assertEqual(packet["evidence"][0]["span_kind"], "extracted_text_lines")
        claims = [r[0] for r in self.rows("SELECT display_text FROM claims")]
        self.assertTrue(any("pdf-unique-token" in text for text in claims))

    def test_pdf_without_extractor_is_skipped_not_fatal(self):
        make_pdf(self.ws / "spec.pdf", "Decision: skipped pdf.")
        self.write("AGENTS.md", "Decision: text still indexed.\n")
        with patch("rso_context.ingest._pdf_text_pdftotext", return_value=None), \
                patch("rso_context.ingest._pdf_text_pypdf", return_value=None):
            result = ingest_project(self.db, self.ws)
        paths = {row[0] for row in self.rows("SELECT relative_path FROM sources")}
        self.assertNotIn("spec.pdf", paths)
        self.assertIn("AGENTS.md", paths)
        self.assertGreaterEqual(result["counters"]["files_skipped"], 1)


# 10. cross-project inbox/pending and doctor warnings --------------------------

class CrossProjectTests(Base):
    def cli(self, *args: str) -> dict:
        from rso_context.cli import main
        import io
        from contextlib import redirect_stdout

        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = main(["--db", str(self.db.path), *args])
        self.assertEqual(code, 0)
        return json.loads(buffer.getvalue())

    def test_pending_and_inbox_without_path_summarize_all_projects(self):
        other = self.root / "other"
        other.mkdir()
        self.write("AGENTS.md", "Decision: first project.\n")
        (other / "AGENTS.md").write_text("Decision: second project.\n", encoding="utf-8")
        ingest_project(self.db, self.ws)
        ingest_project(self.db, other)
        propose_claim(self.db, "First proposal.", agent="codex", path=self.ws)
        propose_claim(self.db, "RSO-CARD/v1 | topic=ui | Second card.", agent="codex", path=other)
        pending = self.cli("pending")
        self.assertEqual(pending["scope"], "all_projects")
        self.assertEqual(pending["totals"]["proposed"], 2)
        inbox = self.cli("inbox")
        self.assertEqual(inbox["scope"], "all_projects")
        self.assertEqual(len(inbox["cards"]), 1)
        one = self.cli("pending", "--path", str(self.ws))
        self.assertIn("claims", one)

    def test_doctor_warns_about_orphans(self):
        note = self.write("notes.md", "Decision: version one must hold.\n")
        ingest_project(self.db, self.ws)
        # Simulate a legacy ledger where superseded chunks were never pruned.
        with self.db.transaction() as connection:
            source = connection.execute("SELECT id FROM sources").fetchone()[0]
            connection.execute(
                "INSERT INTO source_versions(source_id, content_hash, observed_at, text_length) VALUES (?, 'old', 'x', 1)",
                (source,),
            )
            version = connection.execute("SELECT id FROM source_versions WHERE content_hash='old'").fetchone()[0]
            for ordinal in range(5):
                connection.execute(
                    "INSERT INTO chunks(source_version_id, ordinal, line_start, line_end, heading, text, chunk_hash) "
                    "VALUES (?, ?, 1, 1, NULL, '', ?)",
                    (version, ordinal, f"h{ordinal}"),
                )
        report = self.cli("doctor")
        codes = {item["code"] for item in report["warnings"]}
        self.assertIn("orphan_chunks", codes)
        del note


if __name__ == "__main__":
    unittest.main()
