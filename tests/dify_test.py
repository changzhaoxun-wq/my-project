from __future__ import annotations

import json
import sys
import tempfile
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


def main() -> int:
    assert workflow_url("http://dify.example/v1") == "http://dify.example/v1/workflows/run"
    calls: list[dict] = []

    def fake_urlopen(request, timeout):  # type: ignore[no-untyped-def]
        assert timeout == 30
        assert request.headers["Authorization"] == "Bearer test-key"
        body = json.loads(request.data.decode("utf-8"))
        calls.append(body)
        inputs = body["inputs"]
        assert len(inputs["content"]) <= 3_000
        assert int(inputs["output_limit"]) <= 5_000
        task = inputs["task"]
        if task == "analyze_chunk":
            text = f"chunk-{inputs['chunk_number']} summary"
        elif task == "synthesize_analysis":
            text = "whole document synthesis"
        elif task == "generate_source_page":
            text = "# Generated Source\n\nDeepSeek generated [[useful-concept]]."
        else:
            raise AssertionError(task)
        return FakeResponse(
            {
                "data": {
                    "status": "succeeded",
                    "outputs": {"text": text},
                }
            }
        )

    config = DifyWorkflowConfig(
        base_url="http://dify.example/v1",
        api_key="test-key",
        timeout_seconds=30,
        max_input_chars=3_000,
        max_output_chars=5_000,
        chunk_overlap=100,
    )
    generator = DifyWorkflowGenerator(config)
    with patch("md_wiki_ingest.dify.urllib.request.urlopen", side_effect=fake_urlopen):
        analysis = generator.analyze_source(
            source_identity="manual.pdf",
            source_text=("section text\n\n" * 1_000),
        )
        files = generator.generate_files(
            source_identity="manual.pdf",
            source_summary_path="wiki/sources/manual.md",
            analysis=analysis,
            today="2026-06-24",
        )

    assert analysis == "whole document synthesis"
    assert len(files) == 1
    assert files[0].relative_path == "wiki/sources/manual.md"
    assert files[0].content.startswith("---\ntype: source\n")
    assert "[[useful-concept]]" in files[0].content
    assert any(call["inputs"]["task"] == "analyze_chunk" for call in calls)
    assert any(call["inputs"]["task"] == "synthesize_analysis" for call in calls)
    assert calls[-1]["inputs"]["task"] == "generate_source_page"

    with tempfile.TemporaryDirectory(prefix="llm-wiki-dify-") as tmp:
        root = Path(tmp)
        source = root / "input" / "manual.md"
        source.parent.mkdir()
        source.write_text("# Manual\n\nA useful document.", encoding="utf-8")
        workspace = root / "output"
        with patch("md_wiki_ingest.dify.urllib.request.urlopen", side_effect=fake_urlopen):
            documents = ingest_path(workspace, source.parent, dify_config=config)
        assert len(documents) == 1
        assert documents[0].wiki_path.exists()
        assert (workspace / "wiki" / "concepts" / "useful-concept.md").exists()
        assert raw_is_readonly(workspace)

    print("dify test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
