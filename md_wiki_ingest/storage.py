from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable

from .models import LinkRecord


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  slug TEXT NOT NULL,
  source_path TEXT NOT NULL,
  raw_path TEXT NOT NULL,
  wiki_path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  from_doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  target_title TEXT NOT NULL,
  target_slug TEXT NOT NULL,
  label TEXT NOT NULL,
  to_doc_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_documents_slug ON documents(slug);
CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_wiki_path_unique ON documents(wiki_path);
CREATE INDEX IF NOT EXISTS idx_links_from_doc ON links(from_doc_id);
CREATE INDEX IF NOT EXISTS idx_links_target_slug ON links(target_slug);
"""


class WikiDatabase:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def upsert_document(
        self,
        *,
        title: str,
        slug: str,
        source_path: Path,
        raw_path: Path,
        wiki_path: Path,
        sha256: str,
        size_bytes: int,
    ) -> int:
        self.conn.execute(
            """
            INSERT INTO documents(title, slug, source_path, raw_path, wiki_path, sha256, size_bytes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(wiki_path) DO UPDATE SET
              title=excluded.title,
              slug=excluded.slug,
              source_path=excluded.source_path,
              raw_path=excluded.raw_path,
              sha256=excluded.sha256,
              size_bytes=excluded.size_bytes,
              updated_at=CURRENT_TIMESTAMP
            """,
            (
                title,
                slug,
                str(source_path),
                str(raw_path),
                str(wiki_path),
                sha256,
                size_bytes,
            ),
        )
        row = self.conn.execute("SELECT id FROM documents WHERE wiki_path = ?", (str(wiki_path),)).fetchone()
        self.conn.commit()
        return int(row["id"])

    def delete_document_by_wiki_path(self, wiki_path: Path) -> None:
        self.conn.execute("DELETE FROM documents WHERE wiki_path = ?", (str(wiki_path),))
        self.conn.commit()

    def replace_links(
        self,
        from_doc_id: int,
        links: Iterable[tuple[str, str, str]],
    ) -> None:
        self.conn.execute("DELETE FROM links WHERE from_doc_id = ?", (from_doc_id,))
        self.conn.executemany(
            """
            INSERT INTO links(from_doc_id, target_title, target_slug, label, to_doc_id)
            VALUES (
              ?, ?, ?, ?,
              (SELECT id FROM documents
               WHERE (slug = ? OR title = ?)
               ORDER BY
                 CASE
                   WHEN wiki_path LIKE '%/wiki/concepts/%' THEN 0
                   WHEN wiki_path LIKE '%/wiki/sources/%' THEN 1
                   WHEN wiki_path LIKE '%/wiki/entities/%' THEN 2
                   ELSE 3
                 END,
                 id
               LIMIT 1)
            )
            """,
            [
                (from_doc_id, target_title, target_slug, label, target_slug, target_title)
                for target_title, target_slug, label in links
            ],
        )
        self.refresh_resolved_links()
        self.conn.commit()

    def refresh_resolved_links(self) -> None:
        self.conn.execute(
            """
            UPDATE links
            SET to_doc_id = (
              SELECT id FROM documents
              WHERE (documents.slug = links.target_slug OR documents.title = links.target_title)
              ORDER BY
                CASE
                  WHEN documents.wiki_path LIKE '%/wiki/concepts/%' THEN 0
                  WHEN documents.wiki_path LIKE '%/wiki/sources/%' THEN 1
                  WHEN documents.wiki_path LIKE '%/wiki/entities/%' THEN 2
                  ELSE 3
                END,
                id
              LIMIT 1
            )
            """
        )

    def list_documents(self) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT d.*, COUNT(l.id) AS outgoing_links
            FROM documents d
            LEFT JOIN links l ON l.from_doc_id = d.id
            GROUP BY d.id
            ORDER BY d.title COLLATE NOCASE
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def list_links(self, title_or_slug: str | None = None) -> list[LinkRecord]:
        params: tuple[str, ...] = ()
        where = ""
        if title_or_slug:
            where = "WHERE d.slug = ? OR d.title = ?"
            params = (title_or_slug, title_or_slug)
        rows = self.conn.execute(
            f"""
            SELECT d.title AS from_title, l.target_title, l.target_slug, l.label,
                   l.to_doc_id IS NOT NULL AS resolved
            FROM links l
            JOIN documents d ON d.id = l.from_doc_id
            {where}
            ORDER BY d.title COLLATE NOCASE, l.target_title COLLATE NOCASE
            """,
            params,
        ).fetchall()
        return [
            LinkRecord(
                from_title=row["from_title"],
                target_title=row["target_title"],
                target_slug=row["target_slug"],
                label=row["label"],
                resolved=bool(row["resolved"]),
            )
            for row in rows
        ]

    def graph(self) -> dict:
        docs = self.list_documents()
        links = self.list_links()
        return {
            "nodes": [{"id": d["slug"], "title": d["title"], "path": d["wiki_path"]} for d in docs],
            "edges": [
                {
                    "source": link.from_title,
                    "target": link.target_title,
                    "targetSlug": link.target_slug,
                    "label": link.label,
                    "resolved": link.resolved,
                }
                for link in links
            ],
        }
