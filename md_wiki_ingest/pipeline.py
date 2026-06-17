from __future__ import annotations

import hashlib
import shutil
from datetime import date
from pathlib import Path

from .llm import GeneratedFile, LocalGptOssGenerator, LocalLlmConfig
from .models import IngestedDocument
from .parsers import SUPPORTED_EXTENSIONS, parse_source_document
from .source_identity import source_identity_for_path, source_summary_slug_from_identity
from .storage import WikiDatabase
from .wikilinks import extract_wikilinks, markdown_title, slugify

WIKI_TYPE_DIRS = {
    "source": "sources",
    "entity": "entities",
    "concept": "concepts",
    "query": "queries",
    "comparison": "comparisons",
    "synthesis": "synthesis",
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def today() -> str:
    return date.today().isoformat()


def ensure_workspace(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for rel in [
        "raw/sources",
        "raw/assets",
        "wiki/sources",
        "wiki/entities",
        "wiki/concepts",
        "wiki/queries",
        "wiki/comparisons",
        "wiki/synthesis",
        "wiki/media",
        ".llm-wiki",
    ]:
        (root / rel).mkdir(parents=True, exist_ok=True)

    purpose = root / "purpose.md"
    if not purpose.exists():
        purpose.write_text(
            "# Project Purpose\n\nDefine what this wiki is for, what questions it should answer, and what is in or out of scope.\n",
            encoding="utf-8",
        )

    schema = root / "schema.md"
    if not schema.exists():
        schema.write_text(default_schema(), encoding="utf-8")

    for rel, content in {
        "wiki/index.md": "# Index\n\n## Sources\n\n## Entities\n\n## Concepts\n\n## Queries\n\n## Comparisons\n\n## Synthesis\n",
        "wiki/log.md": "# Log\n\n",
        "wiki/overview.md": "---\ntype: overview\ntitle: Overview\ntags: []\nrelated: []\n---\n\n# Overview\n\nThis wiki has not ingested any sources yet.\n",
    }.items():
        path = root / rel
        if not path.exists():
            path.write_text(content, encoding="utf-8")


def default_schema() -> str:
    return """# Wiki Schema

## Page Types

| Type | Directory | Purpose |
|------|-----------|---------|
| entity | wiki/entities/ | Named things such as people, tools, organizations, datasets, standards, products |
| concept | wiki/concepts/ | Ideas, techniques, methods, mechanisms, abstractions |
| source | wiki/sources/ | Source documents uploaded under raw/sources/ |
| query | wiki/queries/ | Open questions under active investigation |
| comparison | wiki/comparisons/ | Side-by-side analysis of related entities or concepts |
| synthesis | wiki/synthesis/ | Cross-cutting conclusions built from multiple sources |
| overview | wiki/ | High-level project summary |

## Naming Conventions

- Files use kebab-case where possible.
- Source pages are routed to `wiki/sources/<source-summary-slug>.md`.
- Concept and entity pages use stable slugs derived from page titles.
- `wiki/index.md` groups entries by type.
- `wiki/log.md` records ingest events in reverse chronological order.

## Frontmatter

All generated pages begin with strict YAML frontmatter:

```yaml
---
type: entity | concept | source | query | comparison | synthesis | overview
title: Human-readable title
created: YYYY-MM-DD
updated: YYYY-MM-DD
tags: []
related: []
sources: []
---
```

## Cross References

- Use `[[page-slug]]` syntax in page bodies.
- Do not put `[[...]]` inside YAML fields; `related` stores bare slugs.
- Source pages cite their original file in `sources`.
"""


def set_raw_writable(root: Path) -> None:
    raw = root / "raw"
    if not raw.exists():
        return
    for path in sorted(raw.rglob("*"), reverse=True):
        try:
            path.chmod(0o755 if path.is_dir() else 0o644)
        except PermissionError:
            pass
    raw.chmod(0o755)
    (raw / "sources").mkdir(parents=True, exist_ok=True)
    (raw / "sources").chmod(0o755)
    (raw / "assets").mkdir(parents=True, exist_ok=True)
    (raw / "assets").chmod(0o755)


def set_raw_readonly(root: Path) -> None:
    raw = root / "raw"
    if not raw.exists():
        return
    for path in raw.rglob("*"):
        path.chmod(0o555 if path.is_dir() else 0o444)
    raw.chmod(0o555)


def discover_inputs(path: Path) -> list[Path]:
    if path.is_file():
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise ValueError(f"Unsupported file type: {path.suffix}. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}")
        return [path]
    if path.is_dir():
        return sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS)
    raise FileNotFoundError(path)


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix, parent = path.stem, path.suffix, path.parent
    i = 2
    while True:
        candidate = parent / f"{stem}-{i}{suffix}"
        if not candidate.exists():
            return candidate
        i += 1


def raw_destination(workspace: Path, import_root: Path, source: Path, data: bytes) -> Path:
    if import_root.is_dir():
        rel = source.resolve().relative_to(import_root.resolve())
    else:
        rel = Path(source.name)
    dest = workspace / "raw" / "sources" / rel
    if not dest.exists():
        return dest
    try:
        if sha256_bytes(dest.read_bytes()) == sha256_bytes(data):
            return dest
    except OSError:
        pass
    return unique_path(dest)


def frontmatter(page_type: str, title: str, sources: list[str], related: list[str] | None = None) -> str:
    d = today()
    safe_title = title.replace('"', '\\"')
    src = ", ".join(f'"{s}"' for s in sources)
    rel = ", ".join(related or [])
    return "\n".join([
        "---",
        f"type: {page_type}",
        f'title: "{safe_title}"',
        f"created: {d}",
        f"updated: {d}",
        "tags: []",
        f"related: [{rel}]",
        f"sources: [{src}]",
        "---",
    ])


def source_summary_markdown(
    *,
    title: str,
    source_identity: str,
    source_slug: str,
    sha256: str,
    body: str,
    links: list[tuple[str, str, str]],
    parser: str,
) -> str:
    related = [target_slug for _, target_slug, _ in links]
    outgoing = "\n".join(f"- [[{target_slug}]] — {label}" for _, target_slug, label in links) or "- None"
    return "\n".join([
        frontmatter("source", f"Source: {source_identity}", [source_identity], related),
        "",
        f"# Source: {source_identity}",
        "",
        "## Source Metadata",
        "",
        f"- Original file: `raw/sources/{source_identity}`",
        f"- Source summary slug: `{source_slug}`",
        f"- Parser: `{parser}`",
        f"- SHA256: `{sha256}`",
        "",
        "## Extracted Links",
        "",
        outgoing,
        "",
        "## Extracted Content",
        "",
        body.rstrip(),
        "",
    ])


def concept_markdown(title: str, slug: str, source_identity: str, source_slug: str) -> str:
    return "\n".join([
        frontmatter("concept", title, [source_identity], [source_slug]),
        "",
        f"# {title}",
        "",
        f"Mentioned by [[{source_slug}]].",
        "",
        "## Notes",
        "",
        "Add curated notes here as this knowledge point is refined.",
        "",
    ])


def ingest_path(workspace: Path, input_path: Path, llm_config: LocalLlmConfig | None = None) -> list[IngestedDocument]:
    ensure_workspace(workspace)
    set_raw_writable(workspace)
    db = WikiDatabase(workspace / ".llm-wiki" / "llm_wiki.db")
    llm = LocalGptOssGenerator(llm_config) if llm_config else None
    ingested: list[IngestedDocument] = []
    try:
        files = discover_inputs(input_path)
        for source in files:
            data = source.read_bytes()
            digest = sha256_bytes(data)
            raw_path = raw_destination(workspace, input_path, source, data)
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, raw_path)

            parsed = parse_source_document(raw_path)
            text = parsed.text
            title = markdown_title(text, raw_path.stem)
            source_identity = source_identity_for_path(workspace, raw_path)
            source_slug = source_summary_slug_from_identity(source_identity)
            wiki_path = workspace / "wiki" / "sources" / f"{source_slug}.md"

            source_summary_path = f"wiki/sources/{source_slug}.md"
            if llm:
                source_doc_id, link_count = ingest_with_llm(
                    workspace=workspace,
                    db=db,
                    llm=llm,
                    source=source,
                    raw_path=raw_path,
                    source_identity=source_identity,
                    source_slug=source_slug,
                    source_summary_path=source_summary_path,
                    source_text=text,
                    sha256=digest,
                    parser=parsed.parser,
                    size_bytes=len(data),
                )
            else:
                source_doc_id, link_count = ingest_without_llm(
                    workspace=workspace,
                    db=db,
                    source=source,
                    raw_path=raw_path,
                    source_identity=source_identity,
                    source_slug=source_slug,
                    source_text=text,
                    sha256=digest,
                    parser=parsed.parser,
                    size_bytes=len(data),
                )
            ingested.append(
                IngestedDocument(
                    id=source_doc_id,
                    title=f"Source: {source_identity}",
                    slug=source_slug,
                    source_path=source.resolve(),
                    raw_path=raw_path.resolve(),
                    wiki_path=wiki_path.resolve(),
                    sha256=digest,
                    link_count=link_count,
                )
            )

        db.refresh_resolved_links()
        rebuild_index(workspace, db)
        update_overview(workspace, db)
        append_log(workspace, ingested)
        return ingested
    finally:
        db.close()
        set_raw_readonly(workspace)



def ingest_without_llm(
    *,
    workspace: Path,
    db: WikiDatabase,
    source: Path,
    raw_path: Path,
    source_identity: str,
    source_slug: str,
    source_text: str,
    sha256: str,
    parser: str,
    size_bytes: int,
) -> tuple[int, int]:
    links = extract_wikilinks(source_text)
    wiki_path = workspace / "wiki" / "sources" / f"{source_slug}.md"
    wiki_text = source_summary_markdown(
        title=markdown_title(source_text, raw_path.stem),
        source_identity=source_identity,
        source_slug=source_slug,
        sha256=sha256,
        body=source_text,
        links=links,
        parser=parser,
    )
    wiki_path.write_text(wiki_text, encoding="utf-8")
    doc_id = db.upsert_document(
        title=f"Source: {source_identity}",
        slug=source_slug,
        source_path=source.resolve(),
        raw_path=raw_path.resolve(),
        wiki_path=wiki_path.resolve(),
        sha256=sha256,
        size_bytes=size_bytes,
    )
    db.replace_links(doc_id, links)
    ensure_link_target_pages(workspace, db, links, source_identity, source_slug)
    return doc_id, len(links)


def ingest_with_llm(
    *,
    workspace: Path,
    db: WikiDatabase,
    llm: LocalGptOssGenerator,
    source: Path,
    raw_path: Path,
    source_identity: str,
    source_slug: str,
    source_summary_path: str,
    source_text: str,
    sha256: str,
    parser: str,
    size_bytes: int,
) -> tuple[int, int]:
    schema = read_optional(workspace / "schema.md")
    purpose = read_optional(workspace / "purpose.md")
    index = read_optional(workspace / "wiki" / "index.md")
    overview = read_optional(workspace / "wiki" / "overview.md")
    analysis = llm.analyze_source(
        schema=schema,
        purpose=purpose,
        source_identity=source_identity,
        source_text=source_text,
    )
    files = llm.generate_files(
        schema=schema,
        purpose=purpose,
        index=index,
        overview=overview,
        source_identity=source_identity,
        source_summary_path=source_summary_path,
        source_text=source_text,
        analysis=analysis,
        today=today(),
    )
    written = write_generated_files(workspace, files)

    if source_summary_path not in written:
        fallback_links = extract_wikilinks(source_text)
        fallback = source_summary_markdown(
            title=markdown_title(source_text, raw_path.stem),
            source_identity=source_identity,
            source_slug=source_slug,
            sha256=sha256,
            body=analysis or source_text,
            links=fallback_links,
            parser=parser,
        )
        target = workspace / source_summary_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(fallback, encoding="utf-8")
        written[source_summary_path] = fallback

    source_doc_id = 0
    source_link_count = 0
    for rel_path, content in written.items():
        if is_aggregate_path(rel_path):
            continue
        full_path = workspace / rel_path
        page_type = infer_type_from_wiki_path(rel_path)
        page_slug = Path(rel_path).stem
        page_title = extract_page_title(content, page_slug)
        page_links = extract_wikilinks(content)
        if page_type == "source" and rel_path == source_summary_path:
            title = f"Source: {source_identity}"
            source_path = source.resolve()
            raw_doc_path = raw_path.resolve()
            digest = sha256
            bytes_count = size_bytes
        else:
            title = page_title
            source_path = Path("")
            raw_doc_path = Path("")
            digest = "generated-by-llm"
            bytes_count = len(content.encode("utf-8"))
        doc_id = db.upsert_document(
            title=title,
            slug=page_slug,
            source_path=source_path,
            raw_path=raw_doc_path,
            wiki_path=full_path.resolve(),
            sha256=digest,
            size_bytes=bytes_count,
        )
        db.replace_links(doc_id, page_links)
        if page_type == "source" and rel_path == source_summary_path:
            source_doc_id = doc_id
            source_link_count = len(page_links)

    if source_doc_id == 0:
        source_path = workspace / source_summary_path
        source_doc_id = db.upsert_document(
            title=f"Source: {source_identity}",
            slug=source_slug,
            source_path=source.resolve(),
            raw_path=raw_path.resolve(),
            wiki_path=source_path.resolve(),
            sha256=sha256,
            size_bytes=size_bytes,
        )
        source_link_count = len(extract_wikilinks(read_optional(source_path)))
    ensure_link_target_pages(workspace, db, extract_wikilinks(read_optional(workspace / source_summary_path)), source_identity, source_slug)
    return source_doc_id, source_link_count


def write_generated_files(workspace: Path, files: list[GeneratedFile]) -> dict[str, str]:
    written: dict[str, str] = {}
    for generated in files:
        rel = generated.relative_path
        target = workspace / rel
        try:
            target.resolve().relative_to(workspace.resolve())
        except ValueError:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(generated.content, encoding="utf-8")
        written[rel] = generated.content
    return written


def read_optional(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def is_aggregate_path(path: str) -> bool:
    return path in {"wiki/index.md", "wiki/log.md", "wiki/overview.md"}


def extract_page_title(content: str, fallback_slug: str) -> str:
    for line in content.splitlines()[:30]:
        stripped = line.strip()
        if stripped.lower().startswith("title:"):
            value = stripped.split(":", 1)[1].strip().strip('"').strip("'")
            if value:
                return value
    return markdown_title(content, fallback_slug.replace("-", " "))


def ensure_link_target_pages(
    workspace: Path,
    db: WikiDatabase,
    links: list[tuple[str, str, str]],
    source_identity: str,
    source_slug: str,
) -> None:
    for target_title, target_slug, _ in links:
        path = workspace / "wiki" / "concepts" / f"{target_slug}.md"
        if not path.exists():
            path.write_text(concept_markdown(target_title, target_slug, source_identity, source_slug), encoding="utf-8")
        db.upsert_document(
            title=target_title,
            slug=target_slug,
            source_path=Path(""),
            raw_path=Path(""),
            wiki_path=path.resolve(),
            sha256="generated-concept",
            size_bytes=path.stat().st_size,
        )


def infer_type_from_wiki_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    for page_type, dirname in WIKI_TYPE_DIRS.items():
        if f"/wiki/{dirname}/" in normalized or normalized.startswith(f"wiki/{dirname}/"):
            return page_type
    if normalized.endswith("/wiki/overview.md") or normalized.endswith("wiki/overview.md"):
        return "overview"
    return "unknown"


def rebuild_index(workspace: Path, db: WikiDatabase) -> None:
    docs = db.list_documents()
    grouped: dict[str, list[dict]] = {k: [] for k in ["source", "entity", "concept", "query", "comparison", "synthesis"]}
    for doc in docs:
        page_type = infer_type_from_wiki_path(doc["wiki_path"])
        if page_type in grouped:
            grouped[page_type].append(doc)

    headings = {
        "source": "Sources",
        "entity": "Entities",
        "concept": "Concepts",
        "query": "Queries",
        "comparison": "Comparisons",
        "synthesis": "Synthesis",
    }
    lines = ["# Index", ""]
    for page_type, heading in headings.items():
        lines.extend([f"## {heading}", ""])
        for doc in sorted(grouped[page_type], key=lambda d: d["title"].lower()):
            slug = doc["slug"]
            lines.append(f"- [[{slug}]] — {doc['title']}")
        lines.append("")
    (workspace / "wiki" / "index.md").write_text("\n".join(lines), encoding="utf-8")


def update_overview(workspace: Path, db: WikiDatabase) -> None:
    docs = db.list_documents()
    source_count = sum(1 for d in docs if infer_type_from_wiki_path(d["wiki_path"]) == "source")
    concept_count = sum(1 for d in docs if infer_type_from_wiki_path(d["wiki_path"]) == "concept")
    content = "\n".join([
        frontmatter("overview", "Overview", [], []),
        "",
        "# Overview",
        "",
        f"This wiki contains {source_count} source page(s) and {concept_count} concept page(s).",
        "",
        "Use [[index]] to browse the generated LLM Wiki structure.",
        "",
    ])
    (workspace / "wiki" / "overview.md").write_text(content, encoding="utf-8")


def append_log(workspace: Path, docs: list[IngestedDocument]) -> None:
    if not docs:
        return
    log_path = workspace / "wiki" / "log.md"
    existing = log_path.read_text(encoding="utf-8") if log_path.exists() else "# Log\n\n"
    lines = [f"## {today()} ingest | Batch import", ""]
    for doc in docs:
        raw_rel = doc.raw_path.relative_to(workspace).as_posix()
        wiki_rel = doc.wiki_path.relative_to(workspace).as_posix()
        lines.append(f"- Ingested `{raw_rel}` -> `{wiki_rel}` ({doc.link_count} link(s))")
    lines.append("")
    log_path.write_text(existing.rstrip() + "\n\n" + "\n".join(lines), encoding="utf-8")


def raw_is_readonly(workspace: Path) -> bool:
    raw = workspace / "raw"
    if not raw.exists():
        return False
    for path in [raw, *raw.rglob("*")]:
        if path.stat().st_mode & 0o222:
            return False
    return True


def workspace_status(workspace: Path) -> dict:
    db_path = workspace / ".llm-wiki" / "llm_wiki.db"
    db = WikiDatabase(db_path)
    try:
        return {
            "workspace": str(workspace.resolve()),
            "rawReadonly": raw_is_readonly(workspace),
            "documents": db.list_documents(),
            "links": [record.__dict__ for record in db.list_links()],
        }
    finally:
        db.close()
