from __future__ import annotations

import html
import os
import re
import secrets
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, HTTPServer

from .db import Database
from .pointers import PlateCache, hydrate_chunk_row


PROJECT_ID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
INT_ID_RE = re.compile(r"^[0-9]+$")


def _esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _bound_project_id(value: str | None) -> str | None:
    if not value or not PROJECT_ID_RE.fullmatch(value):
        return None
    return value


def build_admin_html(database: Database, project_id: str | None = None) -> str:
    """Read-only HTML for projects, sources, pointer chunks, claims, and validations."""
    database.initialize()
    bound = _bound_project_id(project_id)
    cache = PlateCache()
    parts: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        "<title>RSO Context admin</title>",
        "<style>",
        "body{font-family:sans-serif;margin:1.5rem;max-width:1100px}",
        "table{border-collapse:collapse;width:100%;margin:0.5rem 0 1.5rem}",
        "th,td{border:1px solid #ccc;padding:4px 8px;vertical-align:top;font-size:0.9rem}",
        "th{text-align:left;background:#f4f4f4}",
        "pre{white-space:pre-wrap;margin:0;font-size:0.85rem}",
        ".stale{color:#a40;font-weight:600}",
        "h1,h2,h3{margin-bottom:0.4rem}",
        "</style></head><body>",
        "<h1>RSO Context admin</h1>",
        "<p>Read-only viewer. Chunks are pointers; plate text is reconstructed from the live file.</p>",
    ]
    with database.connect() as connection:
        if bound:
            project_rows = connection.execute(
                "SELECT id, display_name, scope, kind, corpus_version FROM projects WHERE id=?",
                (bound,),
            ).fetchall()
        else:
            project_rows = connection.execute(
                "SELECT id, display_name, scope, kind, corpus_version FROM projects "
                "ORDER BY display_name, id"
            ).fetchall()
        if not project_rows:
            parts.append("<p>No projects.</p></body></html>")
            return "\n".join(parts)

        parts.append("<h2>Projects</h2><table><tr><th>Name</th><th>Scope</th><th>Kind</th><th>Corpus</th><th>Id</th></tr>")
        for project in project_rows:
            pid = str(project["id"])
            name = _esc(project["display_name"])
            href = f"/project/{_esc(pid)}" if PROJECT_ID_RE.fullmatch(pid) else "#"
            parts.append(
                "<tr>"
                f"<td><a href=\"{href}\">{name}</a></td>"
                f"<td>{_esc(project['scope'])}</td>"
                f"<td>{_esc(project['kind'])}</td>"
                f"<td>{_esc(project['corpus_version'])}</td>"
                f"<td><code>{_esc(pid)}</code></td>"
                "</tr>"
            )
        parts.append("</table>")

        for project in project_rows:
            pid = str(project["id"])
            parts.append(f"<h2 id=\"p-{_esc(pid)}\">{_esc(project['display_name'])}</h2>")
            parts.append(
                f"<p>scope={_esc(project['scope'])} kind={_esc(project['kind'])} "
                f"corpus_version={_esc(project['corpus_version'])}</p>"
            )

            sources = connection.execute(
                "SELECT id, resolved_path, relative_path, current_hash, active "
                "FROM sources WHERE project_id=? ORDER BY relative_path, id",
                (pid,),
            ).fetchall()
            parts.append("<h3>Sources</h3>")
            parts.append(
                "<table><tr><th>Id</th><th>Path</th><th>Hash</th><th>Active</th></tr>"
            )
            for source in sources:
                parts.append(
                    "<tr>"
                    f"<td>{_esc(source['id'])}</td>"
                    f"<td><code>{_esc(source['relative_path'])}</code><br>"
                    f"<code>{_esc(source['resolved_path'])}</code></td>"
                    f"<td><code>{_esc(source['current_hash'])}</code></td>"
                    f"<td>{'yes' if int(source['active'] or 0) else 'no'}</td>"
                    "</tr>"
                )
            parts.append("</table>")

            chunks = connection.execute(
                """
                SELECT c.id AS chunk_id, c.text, c.heading, c.line_start, c.line_end,
                       c.chunk_hash, c.ordinal, s.relative_path, s.resolved_path,
                       s.current_hash AS source_hash, s.active, v.content_hash
                FROM chunks c
                JOIN source_versions v ON v.id=c.source_version_id
                JOIN sources s ON s.id=v.source_id
                WHERE s.project_id=?
                ORDER BY s.relative_path, c.ordinal, c.id
                """,
                (pid,),
            ).fetchall()
            parts.append("<h3>Chunks (pointers)</h3>")
            parts.append(
                "<table><tr><th>Id</th><th>Path</th><th>Lines</th><th>Hash</th>"
                "<th>Stale</th><th>Text</th></tr>"
            )
            for chunk in chunks:
                row = hydrate_chunk_row(dict(chunk), cache)
                stale = bool(row.get("stale"))
                stale_cell = '<span class="stale">yes</span>' if stale else "no"
                plate = row.get("text") or ""
                parts.append(
                    "<tr>"
                    f"<td>{_esc(row['chunk_id'])}</td>"
                    f"<td><code>{_esc(row['relative_path'])}</code></td>"
                    f"<td>{_esc(row['line_start'])}–{_esc(row['line_end'])}</td>"
                    f"<td><code>{_esc(row['chunk_hash'])}</code></td>"
                    f"<td>{stale_cell}</td>"
                    f"<td><pre>{_esc(plate)}</pre></td>"
                    "</tr>"
                )
            parts.append("</table>")

            claims = connection.execute(
                "SELECT id, display_text, trust_state, created_by FROM claims "
                "WHERE project_id=? ORDER BY updated_at DESC, id",
                (pid,),
            ).fetchall()
            parts.append("<h3>Claims</h3>")
            parts.append(
                "<table><tr><th>Id</th><th>State</th><th>By</th><th>Text</th></tr>"
            )
            for claim in claims:
                parts.append(
                    "<tr>"
                    f"<td><code>{_esc(claim['id'])}</code></td>"
                    f"<td>{_esc(claim['trust_state'])}</td>"
                    f"<td>{_esc(claim['created_by'])}</td>"
                    f"<td>{_esc(claim['display_text'])}</td>"
                    "</tr>"
                )
            parts.append("</table>")

            validations = connection.execute(
                "SELECT v.id, v.claim_id, v.validator, v.result, v.observed_at "
                "FROM validations v JOIN claims c ON c.id=v.claim_id "
                "WHERE c.project_id=? ORDER BY v.observed_at, v.id",
                (pid,),
            ).fetchall()
            parts.append("<h3>Validations</h3>")
            parts.append(
                "<table><tr><th>Id</th><th>Claim</th><th>Validator</th><th>Result</th><th>At</th></tr>"
            )
            for item in validations:
                parts.append(
                    "<tr>"
                    f"<td>{_esc(item['id'])}</td>"
                    f"<td><code>{_esc(item['claim_id'])}</code></td>"
                    f"<td>{_esc(item['validator'])}</td>"
                    f"<td>{_esc(item['result'])}</td>"
                    f"<td>{_esc(item['observed_at'])}</td>"
                    "</tr>"
                )
            parts.append("</table>")

    parts.append("</body></html>")
    return "\n".join(parts)


def _host_allowed(header: str | None, bound_port: int) -> bool:
    """Accept only a loopback Host that names this server's port; blocks DNS rebinding."""
    raw = (header or "").strip()
    if raw.startswith("["):
        host, _, rest = raw.partition("]")
        host, port = host + "]", rest.lstrip(":")
    else:
        host, _, port = raw.partition(":")
    return host in ("127.0.0.1", "localhost", "[::1]") and port in ("", str(bound_port))


class AdminHandler(BaseHTTPRequestHandler):
    database: Database
    csrf_token: str = ""
    validator_default: str = ""

    def _guard_local(self) -> bool:
        """Reject requests whose Host header is not a loopback name (DNS rebinding)."""
        client = self.client_address[0] if self.client_address else ""
        host = self.headers.get("Host")
        if (client not in ("127.0.0.1", "::1") or not _host_is_local(host)
                or not _host_allowed(host, self.server.server_port)):
            self.send_error(403, "Admin is localhost only")
            return False
        return True

    def _send_html(self, body: str, status: int = 200) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if not self._guard_local():
            return
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        if path == "/triage":
            query = parse_qs(parsed.query)
            validator = (query.get("validator") or [self.validator_default])[0].strip()
            project = (query.get("project") or [None])[0]
            message = (query.get("message") or [""])[0]
            try:
                body = build_triage_html(
                    self.database, self.csrf_token, project_id=project,
                    validator_default=validator, message=message,
                )
            except Exception:
                self.send_error(500, "Failed to build triage page")
                return
            self._send_html(body)
            return
        project_id = None
        if path in ("/", "/index.html"):
            project_id = None
        else:
            match = re.fullmatch(r"/project/([^/]+)", path)
            if not match:
                self.send_error(404, "Not found")
                return
            project_id = _bound_project_id(match.group(1))
            if project_id is None:
                self.send_error(404, "Not found")
                return
        try:
            body = build_admin_html(self.database, project_id=project_id)
        except Exception:
            self.send_error(500, "Failed to build page")
            return
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        if not self._guard_local():
            return
        path = urlparse(self.path).path or "/"
        if path != "/triage/validate":
            self.send_error(405, "Read-only")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 65536:
            self.send_error(400, "Invalid form body")
            return
        form = parse_qs(self.rfile.read(length).decode("utf-8", errors="replace"))
        token = (form.get("csrf") or [""])[0]
        if not self.csrf_token or not secrets.compare_digest(token, self.csrf_token):
            self.send_error(403, "Missing or invalid CSRF token")
            return
        origin = self.headers.get("Origin")
        if origin and not _host_is_local(urlparse(origin).netloc):
            self.send_error(403, "Cross-origin request refused")
            return
        claim_id = (form.get("claim_id") or [""])[0].strip()
        result = (form.get("result") or [""])[0].strip().casefold()
        validator = (form.get("validator") or [""])[0].strip()
        if not validator:
            self._send_html(
                build_triage_html(
                    self.database, self.csrf_token,
                    message="Enter your validator name at the top before choosing an action.",
                ),
                400,
            )
            return
        if result not in TRIAGE_RESULTS or not PROJECT_ID_RE.fullmatch(claim_id):
            self.send_error(400, "Invalid claim or result")
            return
        from .audit import record_validation

        try:
            record_validation(
                self.database, claim_id, validator=validator, result=result,
                details={"via": "admin-triage"},
            )
        except ValueError as error:
            self.send_error(400, str(error))
            return
        from urllib.parse import quote

        self.send_response(303)
        self.send_header(
            "Location",
            f"/triage?validator={quote(validator)}&message={quote(f'Recorded {result} by {validator}.')}",
        )
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args) -> None:
        return


def serve_admin(database: Database, port: int = 7432, validator: str | None = None) -> None:
    handler = type(
        "BoundAdminHandler",
        (AdminHandler,),
        {
            "database": database,
            "csrf_token": secrets.token_urlsafe(32),
            "validator_default": (validator or os.environ.get("RSO_VALIDATOR") or "").strip(),
        },
    )
    server = HTTPServer(("127.0.0.1", int(port)), handler)
    url = f"http://127.0.0.1:{int(port)}/"
    print(url, flush=True)
    server.serve_forever()


# --- Validation triage (localhost only, CSRF protected) -----------------------

TRIAGE_RESULTS = ("verified", "disputed", "superseded")
LOCAL_HOST_NAMES = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})
TRIAGE_LIMIT = 200


def _host_is_local(host_header: str | None) -> bool:
    if not host_header:
        return False
    host = host_header.strip().lower()
    if host.startswith("["):
        host = host.split("]", 1)[0] + "]"
    elif ":" in host:
        host = host.rsplit(":", 1)[0]
    return host in LOCAL_HOST_NAMES


def triage_items(database: Database, project_id: str | None = None, limit: int = TRIAGE_LIMIT) -> list[dict[str, object]]:
    """Proposed claims first, then observed claims that no one has validated."""
    database.initialize()
    bound = _bound_project_id(project_id)
    where = " AND c.project_id=?" if bound else ""
    params: tuple = (bound,) if bound else ()
    with database.connect() as connection:
        rows = connection.execute(
            f"""
            SELECT c.id, c.project_id, p.display_name AS project_name, c.display_text, c.trust_state,
                   c.created_by, c.updated_at,
                   (SELECT s.relative_path FROM claim_evidence ce
                      JOIN chunks ch ON ch.id=ce.chunk_id
                      JOIN source_versions v ON v.id=ch.source_version_id
                      JOIN sources s ON s.id=v.source_id
                     WHERE ce.claim_id=c.id ORDER BY s.relative_path LIMIT 1) AS relative_path
            FROM claims c JOIN projects p ON p.id=c.project_id
            WHERE (c.trust_state='proposed'
                   OR (c.trust_state='observed'
                       AND NOT EXISTS (SELECT 1 FROM validations v WHERE v.claim_id=c.id)))
            {where}
            ORDER BY CASE WHEN c.trust_state='proposed' THEN 0 ELSE 1 END, c.updated_at DESC, c.id
            LIMIT ?
            """,
            (*params, int(limit)),
        ).fetchall()
    return [dict(row) for row in rows]


def build_triage_html(
    database: Database,
    csrf_token: str,
    *,
    project_id: str | None = None,
    validator_default: str = "",
    message: str = "",
) -> str:
    items = triage_items(database, project_id)
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        "<title>RSO Context triage</title>",
        "<style>",
        "body{font-family:sans-serif;margin:1.5rem;max-width:1200px}",
        "table{border-collapse:collapse;width:100%}",
        "th,td{border:1px solid #ccc;padding:4px 8px;vertical-align:top;font-size:0.9rem}",
        "th{text-align:left;background:#f4f4f4}",
        "button{margin-right:4px}",
        ".msg{background:#eef7ee;border:1px solid #9c9;padding:6px}",
        ".proposed{font-weight:600}",
        "</style></head><body>",
        '<p><a href="/">Viewer</a> | <strong>Triage</strong></p>',
        "<h1>Validation triage</h1>",
        "<p>Proposed claims are listed first, then observed claims nobody has validated. "
        "Each action records a named validation by the validator name below.</p>",
    ]
    if message:
        parts.append(f'<p class="msg">{_esc(message)}</p>')
    parts.append(
        '<form method="get" action="/triage"><label>Validator name '
        f'<input name="validator" value="{_esc(validator_default)}" placeholder="your name"></label> '
        '<button type="submit">Use this name</button></form>'
    )
    if not items:
        parts.append("<p>Nothing is waiting for validation.</p></body></html>")
        return "\n".join(parts)
    parts.append(
        "<table><tr><th>Project</th><th>State</th><th>Claim</th><th>Source</th><th>By</th><th>Action</th></tr>"
    )
    for item in items:
        state = str(item["trust_state"])
        buttons = []
        for result in TRIAGE_RESULTS:
            buttons.append(
                '<form method="post" action="/triage/validate" style="display:inline">'
                f'<input type="hidden" name="csrf" value="{_esc(csrf_token)}">'
                f'<input type="hidden" name="claim_id" value="{_esc(item["id"])}">'
                f'<input type="hidden" name="validator" value="{_esc(validator_default)}">'
                f'<input type="hidden" name="result" value="{result}">'
                f'<button type="submit">{result.capitalize()}</button></form>'
            )
        cls = ' class="proposed"' if state == "proposed" else ""
        parts.append(
            "<tr>"
            f"<td>{_esc(item['project_name'])}</td>"
            f"<td{cls}>{_esc(state)}</td>"
            f"<td>{_esc(item['display_text'])}</td>"
            f"<td><code>{_esc(item['relative_path'] or '')}</code></td>"
            f"<td>{_esc(item['created_by'])}</td>"
            f"<td>{''.join(buttons)}</td>"
            "</tr>"
        )
    parts.append("</table></body></html>")
    return "\n".join(parts)
