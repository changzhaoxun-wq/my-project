from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class IngestedDocument:
    id: int
    title: str
    slug: str
    source_path: Path
    raw_path: Path
    wiki_path: Path
    sha256: str
    link_count: int


@dataclass(frozen=True)
class LinkRecord:
    from_title: str
    target_title: str
    target_slug: str
    label: str
    resolved: bool
