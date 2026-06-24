from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .dify import DifyWorkflowConfig, DifyWorkflowGenerator, sha256_text
from .models import IngestedDocument
from .parsers import SUPPORTED_EXTENSIONS, parse_source_document
from .source_identity import source_identity_for_path, source_summary_slug_from_identity
from .storage import WikiDatabase
from .wikilinks import extract_wikilinks, markdown_title, slugify

WIKI_TYPE_DIRS = {
    "source": "sources",
    "entity": "entities",
    "concept": "concepts",
    "chunk": "chunks",
    "collection": "collections",
    "query": "queries",
    "comparison": "comparisons",
    "synthesis": "synthesis",
}


@dataclass(frozen=True)
class DirectoryContext:
    identity: str
    title: str
    slug: str
    parent_identity: str | None
    parent_title: str | None
    parent_slug: str | None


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
        "wiki/chunks",
        "wiki/collections",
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
| chunk | wiki/chunks/ | Persistent document chunks containing AI extraction and original extracted text |
| collection | wiki/collections/ | Folder-level groupings that preserve imported directory hierarchy |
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
- Collection pages preserve parent/child folder context from batch imports.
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
    directory_context: DirectoryContext | None = None,
) -> str:
    links = with_directory_link(links, directory_context)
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
        directory_context_section(directory_context),
        "## Extracted Links",
        "",
        outgoing,
        "",
        "## Extracted Content",
        "",
        body.rstrip(),
        "",
    ])


def chunk_source_index_markdown(
    *,
    source_identity: str,
    source_slug: str,
    sha256: str,
    parser: str,
    chunk_slugs: list[str],
    total_chunks: int,
    directory_context: DirectoryContext | None,
) -> str:
    related = [directory_context.slug] if directory_context else []
    lines = [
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
        f"- Completed chunks: {len(chunk_slugs)} / {total_chunks}",
        "",
    ]
    if directory_context:
        lines.extend([
            "## Directory Context",
            "",
            f"- Parent folder: [[{directory_context.slug}]] - {directory_context.identity}",
            "",
        ])
    lines.extend(["## Document Chunks", ""])
    lines.extend(
        f"- [[{chunk_slug}]] - Chunk {index:04d}"
        for index, chunk_slug in enumerate(chunk_slugs, start=1)
    )
    lines.extend([
        "",
        "Each chunk page preserves its extracted source text and its Dify knowledge extraction.",
        "",
    ])
    return "\n".join(lines)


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


def directory_context_for_source(import_root: Path, source: Path) -> DirectoryContext | None:
    if not import_root.is_dir():
        return None
    try:
        rel_parent = source.resolve().parent.relative_to(import_root.resolve())
    except ValueError:
        return None

    root_title = import_root.name or "import-root"
    if rel_parent == Path("."):
        identity = root_title
        title = root_title
        parent_identity = None
        parent_title = None
    else:
        rel_text = rel_parent.as_posix()
        identity = f"{root_title}/{rel_text}"
        title = rel_parent.name
        parent_rel = rel_parent.parent
        if parent_rel == Path("."):
            parent_identity = root_title
            parent_title = root_title
        else:
            parent_identity = f"{root_title}/{parent_rel.as_posix()}"
            parent_title = parent_rel.name

    return DirectoryContext(
        identity=identity,
        title=title,
        slug=collection_slug(identity),
        parent_identity=parent_identity,
        parent_title=parent_title,
        parent_slug=collection_slug(parent_identity) if parent_identity else None,
    )


def collection_slug(identity: str | None) -> str | None:
    if not identity:
        return None
    return f"collection-{source_summary_slug_from_identity(identity)}"


def directory_context_from_identity(identity: str) -> DirectoryContext:
    parts = [part for part in identity.split("/") if part]
    title = parts[-1] if parts else identity
    parent_identity = "/".join(parts[:-1]) if len(parts) > 1 else None
    parent_title = parts[-2] if len(parts) > 1 else None
    return DirectoryContext(
        identity=identity,
        title=title,
        slug=collection_slug(identity) or slugify(identity),
        parent_identity=parent_identity,
        parent_title=parent_title,
        parent_slug=collection_slug(parent_identity) if parent_identity else None,
    )


def ensure_collection_page(workspace: Path, db: WikiDatabase, context: DirectoryContext | None) -> None:
    if context is None:
        return
    if context.parent_identity:
        ensure_collection_page(workspace, db, directory_context_from_identity(context.parent_identity))

    links: list[tuple[str, str, str]] = []
    if context.parent_slug and context.parent_title:
        links.append((context.parent_title, context.parent_slug, f"parent folder: {context.parent_title}"))
    path = workspace / "wiki" / "collections" / f"{context.slug}.md"
    if not path.exists():
        path.write_text(collection_markdown(context, []), encoding="utf-8")
    doc_id = db.upsert_document(
        title=f"Collection: {context.identity}",
        slug=context.slug,
        source_path=Path(""),
        raw_path=Path(""),
        wiki_path=path.resolve(),
        sha256="generated-collection",
        size_bytes=path.stat().st_size,
    )
    db.replace_links(doc_id, links)


def collection_markdown(context: DirectoryContext, source_links: list[tuple[str, str]]) -> str:
    related: list[str] = []
    lines = [
        frontmatter("collection", f"Collection: {context.identity}", [], related),
        "",
        f"# Collection: {context.identity}",
        "",
        "## Folder Context",
        "",
    ]
    if context.parent_slug and context.parent_title:
        lines.append(f"- Parent folder: [[{context.parent_slug}]]")
    else:
        lines.append("- Parent folder: None")
    lines.extend(["", "## Sources", ""])
    if source_links:
        lines.extend(f"- [[{slug}]] — {identity}" for slug, identity in source_links)
    else:
        lines.append("- Sources are added as documents are ingested.")
    lines.append("")
    return "\n".join(lines)


def add_source_to_collection_page(
    workspace: Path,
    db: WikiDatabase,
    context: DirectoryContext | None,
    source_slug: str,
    source_identity: str,
) -> None:
    if context is None:
        return
    path = workspace / "wiki" / "collections" / f"{context.slug}.md"
    existing = path.read_text(encoding="utf-8") if path.exists() else collection_markdown(context, [])
    source_line = f"- [[{source_slug}]] - {source_identity}"
    if f"[[{source_slug}]]" not in existing:
        placeholder = "- Sources are added as documents are ingested."
        if placeholder in existing:
            existing = existing.replace(placeholder, source_line)
        else:
            existing = existing.rstrip() + "\n" + source_line + "\n"
        path.write_text(existing, encoding="utf-8")
    doc_id = db.upsert_document(
        title=f"Collection: {context.identity}",
        slug=context.slug,
        source_path=Path(""),
        raw_path=Path(""),
        wiki_path=path.resolve(),
        sha256="generated-collection",
        size_bytes=path.stat().st_size,
    )
    db.replace_links(doc_id, extract_wikilinks(existing))


def directory_context_section(context: DirectoryContext | None) -> str:
    if context is None:
        return ""
    return "\n".join([
        "## Directory Context",
        "",
        f"- Parent folder: [[{context.slug}]] — {context.identity}",
        "",
    ])


def with_directory_link(
    links: list[tuple[str, str, str]],
    context: DirectoryContext | None,
) -> list[tuple[str, str, str]]:
    if context is None:
        return links
    collection_link = (context.title, context.slug, f"belongs to {context.identity}")
    if any(target_slug == context.slug for _, target_slug, _ in links):
        return links
    return [*links, collection_link]


def add_directory_context_to_markdown(content: str, context: DirectoryContext | None) -> str:
    if context is None or "## Directory Context" in content:
        return content
    section = directory_context_section(context).rstrip()
    if not section:
        return content
    return content.rstrip() + "\n\n" + section + "\n"


def ingest_path(
    workspace: Path,
    input_path: Path,
    dify_config: DifyWorkflowConfig | None = None,
) -> list[IngestedDocument]:
    ensure_workspace(workspace)
    set_raw_writable(workspace)
    db = WikiDatabase(workspace / ".llm-wiki" / "llm_wiki.db")
    dify = DifyWorkflowGenerator(dify_config) if dify_config else None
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
            directory_context = directory_context_for_source(input_path, source)
            ensure_collection_page(workspace, db, directory_context)

            source_summary_path = f"wiki/sources/{source_slug}.md"
            if dify:
                source_doc_id, link_count = ingest_with_dify(
                    workspace=workspace,
                    db=db,
                    dify=dify,
                    source=source,
                    raw_path=raw_path,
                    source_identity=source_identity,
                    source_slug=source_slug,
                    source_summary_path=source_summary_path,
                    source_text=text,
                    sha256=digest,
                    parser=parsed.parser,
                    size_bytes=len(data),
                    directory_context=directory_context,
                )
            else:
                source_doc_id, link_count = ingest_basic(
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
                    directory_context=directory_context,
                )
            add_source_to_collection_page(workspace, db, directory_context, source_slug, source_identity)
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



def ingest_basic(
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
    directory_context: DirectoryContext | None = None,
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
        directory_context=directory_context,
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
    links = with_directory_link(links, directory_context)
    db.replace_links(doc_id, links)
    ensure_link_target_pages(workspace, db, links, source_identity, source_slug)
    return doc_id, len(links)


def ingest_with_dify(
    *,
    workspace: Path,
    db: WikiDatabase,
    dify: DifyWorkflowGenerator,
    source: Path,
    raw_path: Path,
    source_identity: str,
    source_slug: str,
    source_summary_path: str,
    source_text: str,
    sha256: str,
    parser: str,
    size_bytes: int,
    directory_context: DirectoryContext | None = None,
) -> tuple[int, int]:
    chunks = dify.split_source(source_text)
    total_chunks = len(chunks)
    source_path = workspace / source_summary_path
    completed_slugs: list[str] = []

    source_doc_id = db.upsert_document(
        title=f"Source: {source_identity}",
        slug=source_slug,
        source_path=source.resolve(),
        raw_path=raw_path.resolve(),
        wiki_path=source_path.resolve(),
        sha256=sha256,
        size_bytes=size_bytes,
    )
    update_chunk_source_page(
        source_path=source_path,
        db=db,
        source_doc_id=source_doc_id,
        source_identity=source_identity,
        source_slug=source_slug,
        sha256=sha256,
        parser=parser,
        completed_slugs=completed_slugs,
        total_chunks=total_chunks,
        directory_context=directory_context,
    )

    expected_paths: set[Path] = set()
    for chunk_number, chunk_text in enumerate(chunks, start=1):
        chunk_slug = f"{source_slug}--chunk-{chunk_number:04d}"
        relative_path = Path("wiki") / "chunks" / source_slug / f"chunk-{chunk_number:04d}.md"
        chunk_path = workspace / relative_path
        expected_paths.add(chunk_path.resolve())
        chunk_hash = sha256_text(chunk_text)

        if reusable_chunk_file(
            chunk_path,
            source_sha256=sha256,
            chunk_sha256=chunk_hash,
            chunk_number=chunk_number,
            total_chunks=total_chunks,
        ):
            content = chunk_path.read_text(encoding="utf-8")
        else:
            generated = dify.generate_chunk_file(
                source_identity=source_identity,
                source_slug=source_slug,
                source_sha256=sha256,
                chunk_text=chunk_text,
                chunk_number=chunk_number,
                total_chunks=total_chunks,
                today=today(),
            )
            content = generated.content
            atomic_write_text(chunk_path, content)

        page_title = extract_page_title(content, chunk_slug)
        page_links = extract_wikilinks(content)
        chunk_doc_id = db.upsert_document(
            title=page_title,
            slug=chunk_slug,
            source_path=source.resolve(),
            raw_path=raw_path.resolve(),
            wiki_path=chunk_path.resolve(),
            sha256=f"{sha256}:{chunk_hash}",
            size_bytes=len(content.encode("utf-8")),
        )
        concept_links = [link for link in page_links if link[1] != source_slug]
        ensure_link_target_pages(workspace, db, concept_links, source_identity, source_slug)
        db.replace_links(chunk_doc_id, page_links)

        completed_slugs.append(chunk_slug)
        update_chunk_source_page(
            source_path=source_path,
            db=db,
            source_doc_id=source_doc_id,
            source_identity=source_identity,
            source_slug=source_slug,
            sha256=sha256,
            parser=parser,
            completed_slugs=completed_slugs,
            total_chunks=total_chunks,
            directory_context=directory_context,
        )

    remove_stale_chunk_files(workspace, db, source_slug, expected_paths)
    db.refresh_resolved_links()
    db.conn.commit()
    return source_doc_id, len(completed_slugs)


def update_chunk_source_page(
    *,
    source_path: Path,
    db: WikiDatabase,
    source_doc_id: int,
    source_identity: str,
    source_slug: str,
    sha256: str,
    parser: str,
    completed_slugs: list[str],
    total_chunks: int,
    directory_context: DirectoryContext | None,
) -> None:
    content = chunk_source_index_markdown(
        source_identity=source_identity,
        source_slug=source_slug,
        sha256=sha256,
        parser=parser,
        chunk_slugs=completed_slugs,
        total_chunks=total_chunks,
        directory_context=directory_context,
    )
    atomic_write_text(source_path, content)
    db.replace_links(source_doc_id, extract_wikilinks(content))


def reusable_chunk_file(
    path: Path,
    *,
    source_sha256: str,
    chunk_sha256: str,
    chunk_number: int,
    total_chunks: int,
) -> bool:
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return False
    metadata = frontmatter_values(content)
    return (
        metadata.get("source_sha256") == source_sha256
        and metadata.get("chunk_sha256") == chunk_sha256
        and metadata.get("chunk_number") == str(chunk_number)
        and metadata.get("total_chunks") == str(total_chunks)
    )


def frontmatter_values(content: str) -> dict[str, str]:
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    values: dict[str, str] = {}
    for line in lines[1:80]:
        if line.strip() == "---":
            break
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def remove_stale_chunk_files(
    workspace: Path,
    db: WikiDatabase,
    source_slug: str,
    expected_paths: set[Path],
) -> None:
    chunk_dir = workspace / "wiki" / "chunks" / source_slug
    if not chunk_dir.exists():
        return
    for path in chunk_dir.glob("chunk-*.md"):
        if path.resolve() in expected_paths:
            continue
        db.delete_document_by_wiki_path(path.resolve())
        path.unlink()


def extract_page_title(content: str, fallback_slug: str) -> str:
    for line in content.splitlines()[:30]:
        stripped = line.strip()
        if stripped.lower().startswith("title:"):
            value = stripped.split(":", 1)[1].strip().strip('"').strip("'")
            if value:
                return value
    return markdown_title(content, fallback_slug.replace("-", " "))


def extract_page_slug(content: str, fallback_slug: str) -> str:
    for line in content.splitlines()[:40]:
        stripped = line.strip()
        if stripped.lower().startswith("chunk_id:"):
            value = stripped.split(":", 1)[1].strip().strip('"').strip("'")
            if value:
                return value
    return fallback_slug


def ensure_link_target_pages(
    workspace: Path,
    db: WikiDatabase,
    links: list[tuple[str, str, str]],
    source_identity: str,
    source_slug: str,
) -> None:
    for target_title, target_slug, _ in links:
        existing = existing_wiki_page_for_slug(workspace, target_slug)
        if existing is not None and f"/wiki/collections/{target_slug}.md" in existing.as_posix():
            continue
        path = workspace / "wiki" / "concepts" / f"{target_slug}.md"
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


def existing_wiki_page_for_slug(workspace: Path, slug: str) -> Path | None:
    for dirname in WIKI_TYPE_DIRS.values():
        path = workspace / "wiki" / dirname / f"{slug}.md"
        if path.exists():
            return path
    return None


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
    grouped: dict[str, list[dict]] = {k: [] for k in ["source", "entity", "concept", "collection", "query", "comparison", "synthesis"]}
    for doc in docs:
        page_type = infer_type_from_wiki_path(doc["wiki_path"])
        if page_type in grouped:
            grouped[page_type].append(doc)

    headings = {
        "source": "Sources",
        "entity": "Entities",
        "concept": "Concepts",
        "collection": "Collections",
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
    chunk_count = sum(1 for d in docs if infer_type_from_wiki_path(d["wiki_path"]) == "chunk")
    collection_count = sum(1 for d in docs if infer_type_from_wiki_path(d["wiki_path"]) == "collection")
    content = "\n".join([
        frontmatter("overview", "Overview", [], []),
        "",
        "# Overview",
        "",
        f"This wiki contains {source_count} source page(s), {chunk_count} persistent chunk page(s), {concept_count} concept page(s), and {collection_count} collection page(s).",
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
