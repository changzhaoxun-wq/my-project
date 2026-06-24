from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .dify import DifyWorkflowConfig
from .pipeline import ensure_workspace, ingest_path, workspace_status
from .server import run_server
from .storage import WikiDatabase


def cmd_init(args: argparse.Namespace) -> int:
    ensure_workspace(Path(args.workspace))
    print(f"Initialized workspace: {Path(args.workspace).resolve()}")
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    dify_config = None
    if args.use_dify:
        base_url = args.dify_base_url or os.environ.get("DIFY_BASE_URL", "")
        api_key = args.dify_api_key or os.environ.get("DIFY_API_KEY", "")
        if not base_url or not api_key:
            raise SystemExit(
                "Dify mode requires --dify-base-url/--dify-api-key "
                "or DIFY_BASE_URL/DIFY_API_KEY environment variables"
            )
        dify_config = DifyWorkflowConfig(
            base_url=base_url,
            api_key=api_key,
            output_key=args.dify_output_key,
            user=args.dify_user,
            timeout_seconds=args.dify_timeout,
            max_input_chars=min(args.dify_max_input_chars, 8_000),
            max_output_chars=min(args.dify_max_output_chars, 5_000),
            chunk_overlap=args.dify_chunk_overlap,
            max_chunks=args.dify_max_chunks,
            retries=args.dify_retries,
        )
    docs = ingest_path(Path(args.workspace), Path(args.input), dify_config=dify_config)
    payload = {
        "ok": True,
        "count": len(docs),
        "documents": [doc.__dict__ | {
            "source_path": str(doc.source_path),
            "raw_path": str(doc.raw_path),
            "wiki_path": str(doc.wiki_path),
        } for doc in docs],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_links(args: argparse.Namespace) -> int:
    db = WikiDatabase(Path(args.workspace) / ".llm-wiki" / "llm_wiki.db")
    try:
        links = [record.__dict__ for record in db.list_links(args.title)]
    finally:
        db.close()
    print(json.dumps({"ok": True, "links": links}, ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    print(json.dumps(workspace_status(Path(args.workspace)), ensure_ascii=False, indent=2))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    run_server(Path(args.workspace), args.host, args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="md-wiki-ingest",
        description="Ingest Markdown files into an LLM Wiki style workspace.",
    )
    parser.add_argument("--workspace", default="knowledge_base", help="LLM Wiki workspace directory")
    sub = parser.add_subparsers(dest="command", required=True)

    init_p = sub.add_parser("init", help="Create raw/wiki/schema workspace")
    init_p.set_defaults(func=cmd_init)

    ingest_p = sub.add_parser("ingest", help="Ingest one document file or a folder")
    ingest_p.add_argument("input", help="MD/PDF/Word file or folder")
    ingest_p.add_argument("--use-dify", action="store_true", help="Use a published Dify Workflow API to generate LLM Wiki pages")
    ingest_p.add_argument("--dify-base-url", help="Dify API base URL, usually http(s)://host/v1; defaults to DIFY_BASE_URL")
    ingest_p.add_argument("--dify-api-key", help="Dify Workflow API key; defaults to DIFY_API_KEY")
    ingest_p.add_argument("--dify-output-key", default="text", help="Workflow End node output variable containing generated text")
    ingest_p.add_argument("--dify-user", default="llm-wiki-ingest", help="Dify API end-user identifier")
    ingest_p.add_argument("--dify-timeout", type=int, default=120, help="Timeout seconds for one blocking workflow call")
    ingest_p.add_argument("--dify-retries", type=int, default=2, help="Retries for transient Dify API failures")
    ingest_p.add_argument("--dify-max-input-chars", type=int, default=6000, help="Characters sent in one Dify call; hard-capped at 8000")
    ingest_p.add_argument("--dify-max-output-chars", type=int, default=5000, help="Characters accepted from one Dify call; hard-capped at 5000")
    ingest_p.add_argument("--dify-chunk-overlap", type=int, default=400, help="Overlapping characters between Dify input chunks")
    ingest_p.add_argument("--dify-max-chunks", type=int, default=0, help="Maximum Dify chunks per source; 0 means no limit")
    ingest_p.set_defaults(func=cmd_ingest)

    links_p = sub.add_parser("links", help="List parsed wikilink relations")
    links_p.add_argument("--title", help="Filter by document title or slug")
    links_p.set_defaults(func=cmd_links)

    status_p = sub.add_parser("status", help="Show documents, links, and raw readonly status")
    status_p.set_defaults(func=cmd_status)

    serve_p = sub.add_parser("serve", help="Run a small stdlib HTTP API")
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--port", type=int, default=8765)
    serve_p.set_defaults(func=cmd_serve)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
