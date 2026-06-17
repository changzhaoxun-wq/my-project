from __future__ import annotations

import json
import shutil
import sqlite3
import stat
import sys
import tempfile
import zipfile
from pathlib import Path
from shutil import which

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from md_wiki_ingest.pipeline import ingest_path, raw_is_readonly  # noqa: E402


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def create_docx(path: Path, paragraphs: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(
        "<w:p><w:r><w:t>{}</w:t></w:r></w:p>".format(
            p.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        )
        for p in paragraphs
    )
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>{body}</w:body>
</w:document>"""
    content_types = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""
    rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>"""
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document_xml)


def create_pdf(path: Path, text: str) -> None:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    objects = [
        "1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        "2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        "3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        "4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    stream = f"BT /F1 16 Tf 72 720 Td ({escaped}) Tj ET"
    objects.append(f"5 0 obj\n<< /Length {len(stream.encode('latin-1'))} >>\nstream\n{stream}\nendstream\nendobj\n")
    chunks = [b"%PDF-1.4\n"]
    offsets = [0]
    for obj in objects:
        offsets.append(sum(len(c) for c in chunks))
        chunks.append(obj.encode("latin-1"))
    xref_offset = sum(len(c) for c in chunks)
    xref = [f"xref\n0 {len(objects) + 1}\n", "0000000000 65535 f \n"]
    xref.extend(f"{offset:010d} 00000 n \n" for offset in offsets[1:])
    trailer = f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
    chunks.append("".join(xref).encode("latin-1"))
    chunks.append(trailer.encode("latin-1"))
    path.write_bytes(b"".join(chunks))


def assert_exists(path: Path) -> None:
    assert path.exists(), f"missing: {path}"


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="llm-wiki-md-ingest-"))
    try:
        src = tmp / "input"
        kb = tmp / "kb"
        write(src / "alpha.md", "# Alpha\n\nLinks to [[Beta]] and [[Gamma|G]].\n")
        write(src / "nested" / "beta.md", "# Beta\n\nBack to [[Alpha#Intro]].\n")
        write(src / "nested" / "gamma.md", "# Gamma\n\nNo outgoing links.\n")
        create_docx(src / "word-beta.docx", ["Word Beta", "Links to [[Alpha]] and [[Gamma|G]]."])
        expected_titles = {"Alpha", "Beta", "Gamma", "Word Beta"}

        if which("pdftotext"):
            create_pdf(src / "pdf-delta.pdf", "PDF Delta links to [[Alpha]]")
            expected_titles.add("PDF Delta links to [[Alpha]]")

        single_docs = ingest_path(kb, src / "alpha.md")
        assert len(single_docs) == 1

        batch_docs = ingest_path(kb, src)
        assert len(batch_docs) == len(expected_titles)

        assert_exists(kb / "purpose.md")
        assert_exists(kb / "schema.md")
        assert_exists(kb / "raw" / "sources")
        assert_exists(kb / "wiki" / "index.md")
        assert_exists(kb / "raw" / "assets")
        assert_exists(kb / "wiki" / "sources")
        assert_exists(kb / "wiki" / "concepts")
        assert_exists(kb / "wiki" / "entities")
        assert_exists(kb / "wiki" / "queries")
        assert_exists(kb / "wiki" / "comparisons")
        assert_exists(kb / "wiki" / "synthesis")
        assert_exists(kb / "wiki" / "log.md")
        assert_exists(kb / "wiki" / "overview.md")
        assert_exists(kb / "wiki" / "sources" / "alpha.md")
        assert_exists(kb / "wiki" / "sources" / "6-nested--4-beta--qqixog.md")
        assert_exists(kb / "wiki" / "sources" / "6-nested--5-gamma--1wmwtfb.md")
        assert_exists(kb / "wiki" / "sources" / "word-beta.md")
        assert_exists(kb / "wiki" / "concepts" / "alpha.md")
        assert_exists(kb / "wiki" / "concepts" / "beta.md")
        assert_exists(kb / "wiki" / "concepts" / "gamma.md")
        assert raw_is_readonly(kb), "raw/ is not read-only"

        conn = sqlite3.connect(kb / ".llm-wiki" / "llm_wiki.db")
        conn.row_factory = sqlite3.Row
        try:
            docs = conn.execute("SELECT title, slug FROM documents ORDER BY title").fetchall()
            doc_titles = {row["title"] for row in docs}
            assert {f"Source: {name}" for name in ["alpha.md", "nested/beta.md", "nested/gamma.md", "word-beta.docx"]}.issubset(doc_titles)
            assert {"Alpha", "Beta", "Gamma"}.issubset(doc_titles)
            links = conn.execute(
                """
                SELECT d.title AS source, l.target_title, l.label, l.to_doc_id IS NOT NULL AS resolved
                FROM links l
                JOIN documents d ON d.id = l.from_doc_id
                ORDER BY source, target_title
                """
            ).fetchall()
        finally:
            conn.close()

        serializable = [dict(row) for row in links]
        assert len(serializable) >= 5, json.dumps(serializable, ensure_ascii=False)
        assert all(row["resolved"] for row in serializable), json.dumps(serializable, ensure_ascii=False)
        assert any(row["source"] == "Source: alpha.md" and row["target_title"] == "Beta" for row in serializable)
        assert any(row["source"] == "Source: alpha.md" and row["target_title"] == "Gamma" and row["label"] == "G" for row in serializable)
        assert any(row["source"] == "Source: nested/beta.md" and row["target_title"] == "Alpha" for row in serializable)
        assert any(row["source"] == "Source: word-beta.docx" and row["target_title"] == "Alpha" for row in serializable)

        for raw_file in (kb / "raw").rglob("*"):
            mode = raw_file.stat().st_mode
            assert not (mode & stat.S_IWUSR), f"raw path is writable: {raw_file}"

        print("smoke test passed")
        return 0
    finally:
        if tmp.exists():
            raw = tmp / "kb" / "raw"
            for path in sorted(raw.rglob("*"), reverse=True) if raw.exists() else []:
                path.chmod(0o755 if path.is_dir() else 0o644)
            if raw.exists():
                raw.chmod(0o755)
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
