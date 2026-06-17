from __future__ import annotations

import argparse
import json
from pathlib import Path

from .llm import LocalLlmConfig
from .pipeline import ensure_workspace, ingest_path, workspace_status
from .server import run_server
from .storage import WikiDatabase


def cmd_init(args: argparse.Namespace) -> int:
    ensure_workspace(Path(args.workspace))
    print(f"Initialized workspace: {Path(args.workspace).resolve()}")
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    llm_config = None
    if args.use_llm:
        llm_config = LocalLlmConfig(
            model_path=Path(args.llm_model),
            max_source_chars=args.llm_max_source_chars,
            analysis_tokens=args.llm_analysis_tokens,
            generation_tokens=args.llm_generation_tokens,
            temperature=args.llm_temperature,
            reasoning=args.llm_reasoning,
        )
    docs = ingest_path(Path(args.workspace), Path(args.input), llm_config=llm_config)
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
    ingest_p.add_argument("--use-llm", action="store_true", help="Use local gpt-oss model to generate LLM Wiki pages")
    ingest_p.add_argument("--llm-model", default="/home/changzhaoxun/713/techmanualqa/models/gpt-oss-20b", help="Local HuggingFace model path")
    ingest_p.add_argument("--llm-max-source-chars", type=int, default=60000, help="Max extracted source characters sent to the model per source")
    ingest_p.add_argument("--llm-analysis-tokens", type=int, default=1024, help="Max new tokens for Stage 1 analysis")
    ingest_p.add_argument("--llm-generation-tokens", type=int, default=4096, help="Max new tokens for Stage 2 FILE-block generation")
    ingest_p.add_argument("--llm-temperature", type=float, default=0.2, help="Generation temperature")
    ingest_p.add_argument("--llm-reasoning", choices=["low", "medium", "high"], default="low", help="gpt-oss reasoning effort hint")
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
