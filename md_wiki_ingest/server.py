from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .dify import DifyWorkflowConfig, config_from_environment
from .pipeline import ingest_path, workspace_status
from .storage import WikiDatabase


class ApiHandler(BaseHTTPRequestHandler):
    workspace: Path
    dify_config: DifyWorkflowConfig | None

    def write_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        data = self.rfile.read(length).decode("utf-8")
        return json.loads(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self.write_json(200, {"ok": True})
            return
        if parsed.path == "/status":
            self.write_json(200, workspace_status(self.workspace))
            return
        if parsed.path == "/relations":
            qs = parse_qs(parsed.query)
            title = qs.get("title", [None])[0]
            db = WikiDatabase(self.workspace / ".llm-wiki" / "llm_wiki.db")
            try:
                links = [record.__dict__ for record in db.list_links(title)]
            finally:
                db.close()
            self.write_json(200, {"ok": True, "links": links})
            return
        self.write_json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/ingest":
            self.write_json(404, {"ok": False, "error": "not found"})
            return
        try:
            payload = self.read_json_body()
            input_path = payload.get("path")
            if not input_path:
                self.write_json(400, {"ok": False, "error": "missing JSON field: path"})
                return
            docs = ingest_path(self.workspace, Path(input_path), dify_config=self.dify_config)
            self.write_json(
                200,
                {
                    "ok": True,
                    "count": len(docs),
                    "documents": [
                        {
                            "id": doc.id,
                            "title": doc.title,
                            "slug": doc.slug,
                            "sourcePath": str(doc.source_path),
                            "rawPath": str(doc.raw_path),
                            "wikiPath": str(doc.wiki_path),
                            "sha256": doc.sha256,
                            "linkCount": doc.link_count,
                        }
                        for doc in docs
                    ],
                },
            )
        except Exception as exc:  # noqa: BLE001 - API should return JSON errors
            self.write_json(500, {"ok": False, "error": str(exc)})

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"[md-wiki-api] {self.address_string()} - {fmt % args}")


def run_server(workspace: Path, host: str, port: int) -> None:
    ApiHandler.workspace = workspace
    ApiHandler.dify_config = config_from_environment()
    httpd = ThreadingHTTPServer((host, port), ApiHandler)
    print(f"Serving {workspace.resolve()} on http://{host}:{port}")
    httpd.serve_forever()
