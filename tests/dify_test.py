from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from md_wiki_ingest.dify import DifyWorkflowConfig, DifyWorkflowGenerator, workflow_url
from md_wiki_ingest.pipeline import ingest_path, raw_is_readonly


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")


def response_for_chunk(chunk_number: str) -> FakeResponse:
    return FakeResponse(
        {
            "data": {
                "status": "succeeded",
                "outputs": {
                    "text": (
                        "## Chunk Knowledge\n\n"
                        f"Chunk {chunk_number} contains [[useful-concept]]."
                    )
                },
            }
        }
    )


def database_counts(workspace: Path) -> tuple[int, int]:
    connection = sqlite3.connect(workspace / ".llm-wiki" / "llm_wiki.db")
    try:
        chunk_count = connection.execute(
            "SELECT COUNT(*) FROM documents WHERE wiki_path LIKE '%/wiki/chunks/%'"
        ).fetchone()[0]
        unresolved = connection.execute(
            "SELECT COUNT(*) FROM links WHERE to_doc_id IS NULL"
        ).fetchone()[0]
        return int(chunk_count), int(unresolved)
    finally:
        connection.close()


def main() -> int:
    assert workflow_url("http://dify.example/v1") == "http://dify.example/v1/workflows/run"
    config = DifyWorkflowConfig(
        base_url="http://dify.example/v1",
        api_key="test-key",
        timeout_seconds=30,
        max_input_chars=3_000,
        max_output_chars=5_000,
        chunk_overlap=100,
        retries=0,
    )

    generator = DifyWorkflowGenerator(config)
    chunks = generator.split_source("section text\n\n" * 1_000)
    assert len(chunks) > 2

    direct_calls: list[int] = []

    def direct_urlopen(request, timeout):  # type: ignore[no-untyped-def]
        assert timeout == 30
        assert request.headers["Authorization"] == "Bearer test-key"
        body = json.loads(request.data.decode("utf-8"))
        inputs = body["inputs"]
        assert inputs["task"] == "generate_chunk_page"
        assert len(inputs["content"]) <= 3_000
        assert int(inputs["output_limit"]) <= 5_000
        direct_calls.append(int(inputs["chunk_number"]))
        return response_for_chunk(inputs["chunk_number"])

    with patch("md_wiki_ingest.dify.urllib.request.urlopen", side_effect=direct_urlopen):
        generated = generator.generate_chunk_file(
            source_identity="manual.pdf",
            source_slug="manual",
            source_sha256="source-hash",
            chunk_text=chunks[0],
            chunk_number=1,
            total_chunks=len(chunks),
            today="2026-06-24",
        )

    assert direct_calls == [1]
    assert generated.relative_path == "wiki/chunks/manual/chunk-0001.md"
    assert generated.content.startswith("---\ntype: chunk\n")
    assert 'source_sha256: "source-hash"' in generated.content
    assert "chunk_sha256:" in generated.content
    assert "## Extracted Source Text" in generated.content
    assert "section text" in generated.content
    assert "[[useful-concept]]" in generated.content

    with tempfile.TemporaryDirectory(prefix="llm-wiki-dify-resume-") as tmp:
        root = Path(tmp)
        source = root / "input" / "manual.md"
        source.parent.mkdir()
        source.write_text("section text\n\n" * 1_000, encoding="utf-8")
        workspace = root / "output"
        first_run_calls: list[int] = []

        def failing_urlopen(request, timeout):  # type: ignore[no-untyped-def]
            body = json.loads(request.data.decode("utf-8"))
            chunk_number = int(body["inputs"]["chunk_number"])
            first_run_calls.append(chunk_number)
            if chunk_number == 3:
                raise urllib.error.URLError("simulated interruption")
            return response_for_chunk(str(chunk_number))

        try:
            with patch("md_wiki_ingest.dify.urllib.request.urlopen", side_effect=failing_urlopen):
                ingest_path(workspace, source.parent, dify_config=config)
        except RuntimeError as exc:
            assert "Dify workflow request failed" in str(exc)
        else:
            raise AssertionError("Expected the first ingest run to fail")

        assert first_run_calls == [1, 2, 3]
        completed_after_failure = sorted((workspace / "wiki" / "chunks" / "manual").glob("*.md"))
        assert [path.name for path in completed_after_failure] == ["chunk-0001.md", "chunk-0002.md"]
        source_page = (workspace / "wiki" / "sources" / "manual.md").read_text(encoding="utf-8")
        assert f"Completed chunks: 2 / {len(chunks)}" in source_page
        chunk_count, unresolved = database_counts(workspace)
        assert chunk_count == 2
        assert unresolved == 0
        assert raw_is_readonly(workspace)

        resume_calls: list[int] = []

        def successful_urlopen(request, timeout):  # type: ignore[no-untyped-def]
            body = json.loads(request.data.decode("utf-8"))
            chunk_number = int(body["inputs"]["chunk_number"])
            resume_calls.append(chunk_number)
            return response_for_chunk(str(chunk_number))

        with patch("md_wiki_ingest.dify.urllib.request.urlopen", side_effect=successful_urlopen):
            documents = ingest_path(workspace, source.parent, dify_config=config)

        assert len(documents) == 1
        assert resume_calls == list(range(3, len(chunks) + 1))
        chunk_files = sorted((workspace / "wiki" / "chunks" / "manual").glob("*.md"))
        assert len(chunk_files) == len(chunks)
        final_source_page = documents[0].wiki_path.read_text(encoding="utf-8")
        assert f"Completed chunks: {len(chunks)} / {len(chunks)}" in final_source_page
        assert "[[manual--chunk-0001]]" in final_source_page
        assert "[[manual--chunk-0002]]" in final_source_page
        assert (workspace / "wiki" / "concepts" / "useful-concept.md").exists()
        chunk_count, unresolved = database_counts(workspace)
        assert chunk_count == len(chunks)
        assert unresolved == 0
        assert raw_is_readonly(workspace)

    print("dify test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
