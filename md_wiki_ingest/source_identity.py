from __future__ import annotations

import unicodedata
from pathlib import Path

RAW_SOURCES_PREFIX = "raw/sources/"
MAX_SOURCE_SUMMARY_SLUG_LENGTH = 120
FALLBACK_SOURCE_PART = "source"


def source_identity_for_path(workspace: Path, source_path: Path) -> str:
    try:
        rel = source_path.resolve().relative_to((workspace / "raw" / "sources").resolve())
        return rel.as_posix()
    except ValueError:
        return source_path.name


def source_summary_slug_from_identity(source_identity: str) -> str:
    without_ext = source_identity.rsplit(".", 1)[0] if "." in source_identity.split("/")[-1] else source_identity
    parts = [part.strip() for part in without_ext.split("/") if part.strip()]
    if len(parts) <= 1:
        return readable_slug_part(parts[0] if parts else FALLBACK_SOURCE_PART)[0]

    hash_part = stable_slug_hash(source_identity)
    slug = "--".join(
        f"{structural_len}-{readable}"
        for readable, structural_len in (readable_slug_part(part) for part in parts)
    )
    full = f"{slug}--{hash_part}"
    if len(full) <= MAX_SOURCE_SUMMARY_SLUG_LENGTH:
        return full
    readable_limit = MAX_SOURCE_SUMMARY_SLUG_LENGTH - len(hash_part) - 2
    prefix = slug[:readable_limit].rstrip("-")
    return f"{prefix or FALLBACK_SOURCE_PART}--{hash_part}"


def readable_slug_part(part: str) -> tuple[str, int]:
    normalized = unicodedata.normalize("NFKC", part).strip().lower()
    chars: list[str] = []
    last_dash = False
    for ch in normalized:
        if ch.isalnum():
            chars.append(ch)
            last_dash = False
        elif not last_dash:
            chars.append("-")
            last_dash = True
    structural = "".join(chars).strip("-")
    readable = "-".join(filter(None, structural.split("-"))) or FALLBACK_SOURCE_PART
    return readable, max(1, len(structural or FALLBACK_SOURCE_PART))


def stable_slug_hash(value: str) -> str:
    h = 0x811C9DC5
    for ch in value:
        h ^= ord(ch)
        h = (h * 0x01000193) & 0xFFFFFFFF
    return base36(h)


def base36(value: int) -> str:
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    if value == 0:
        return "0"
    out = ""
    while value:
        value, rem = divmod(value, 36)
        out = alphabet[rem] + out
    return out
