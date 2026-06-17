from __future__ import annotations

import html
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET


SUPPORTED_EXTENSIONS = {".md", ".markdown", ".pdf", ".docx", ".doc"}


@dataclass(frozen=True)
class ParsedDocument:
    text: str
    parser: str


def parse_source_document(path: Path) -> ParsedDocument:
    suffix = path.suffix.lower()
    if suffix in {".md", ".markdown"}:
        return ParsedDocument(path.read_text(encoding="utf-8"), "markdown")
    if suffix == ".docx":
        return ParsedDocument(parse_docx(path), "docx")
    if suffix == ".pdf":
        return ParsedDocument(parse_pdf(path), "pdftotext")
    if suffix == ".doc":
        return ParsedDocument(parse_doc(path), "antiword/libreoffice")
    raise ValueError(f"Unsupported file type: {path.suffix}. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}")


def parse_pdf(path: Path) -> str:
    pdftotext = shutil.which("pdftotext")
    if not pdftotext:
        raise RuntimeError("PDF parsing requires `pdftotext` from poppler-utils. Install it or convert the PDF to Markdown first.")
    result = subprocess.run(
        [pdftotext, "-layout", str(path), "-"],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError(f"pdftotext failed for {path}: {result.stderr.strip()}")
    text = result.stdout.strip()
    if not text:
        raise RuntimeError(f"PDF contains no extractable text: {path}")
    return text


def parse_doc(path: Path) -> str:
    antiword = shutil.which("antiword")
    if antiword:
        result = subprocess.run(
            [antiword, str(path)],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()

    soffice = shutil.which("libreoffice") or shutil.which("soffice")
    if soffice:
        with tempfile.TemporaryDirectory(prefix="llm-wiki-doc-") as tmp:
            out_dir = Path(tmp)
            result = subprocess.run(
                [soffice, "--headless", "--convert-to", "docx", "--outdir", str(out_dir), str(path)],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            converted = out_dir / f"{path.stem}.docx"
            if result.returncode == 0 and converted.exists():
                return parse_docx(converted)
            detail = (result.stderr or result.stdout).strip()
            raise RuntimeError(f"Failed to convert DOC with LibreOffice: {detail}")

    raise RuntimeError("DOC parsing requires `antiword` or `libreoffice`/`soffice`. Prefer uploading .docx when possible.")


def parse_docx(path: Path) -> str:
    paragraphs: list[str] = []
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        xml_names = [
            "word/document.xml",
            *sorted(n for n in names if n.startswith("word/header") and n.endswith(".xml")),
            *sorted(n for n in names if n.startswith("word/footer") and n.endswith(".xml")),
        ]
        for name in xml_names:
            if name not in names:
                continue
            root = ET.fromstring(zf.read(name))
            paragraphs.extend(_docx_paragraphs(root))
    text = "\n\n".join(p for p in paragraphs if p.strip()).strip()
    if not text:
        raise RuntimeError(f"DOCX contains no extractable text: {path}")
    return text


def _docx_paragraphs(root: ET.Element) -> list[str]:
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs: list[str] = []
    for para in root.findall(".//w:p", ns):
        parts: list[str] = []
        for node in para.iter():
            tag = node.tag.rsplit("}", 1)[-1]
            if tag == "t" and node.text:
                parts.append(node.text)
            elif tag == "tab":
                parts.append("\t")
            elif tag == "br":
                parts.append("\n")
        text = html.unescape("".join(parts)).strip()
        if text:
            paragraphs.append(text)
    return paragraphs
