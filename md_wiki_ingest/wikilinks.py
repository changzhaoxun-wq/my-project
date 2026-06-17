from __future__ import annotations

import re
import unicodedata

WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\[\]\n]+)\]\]")


def slugify(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip().lower()
    out: list[str] = []
    last_dash = False
    for ch in normalized:
        if ch.isalnum():
            out.append(ch)
            last_dash = False
        elif ch in {"-", "_"}:
            out.append(ch)
            last_dash = False
        elif not last_dash:
            out.append("-")
            last_dash = True
    slug = "".join(out).strip("-")
    return slug or "untitled"


def normalize_wikilink_target(raw: str) -> tuple[str, str]:
    left, _, alias = raw.partition("|")
    target = left.split("#", 1)[0].strip()
    label = alias.strip() or left.strip()
    return target, label


def extract_wikilinks(markdown: str) -> list[tuple[str, str, str]]:
    links: list[tuple[str, str, str]] = []
    for match in WIKILINK_RE.finditer(markdown):
        raw = match.group(1).strip()
        if not raw:
            continue
        target, label = normalize_wikilink_target(raw)
        if not target:
            continue
        links.append((target, slugify(target), label))
    return links


def markdown_title(markdown: str, fallback: str) -> str:
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            title = stripped[2:].strip()
            if title:
                return title
    for line in markdown.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped:
            return stripped[:120]
    return fallback
