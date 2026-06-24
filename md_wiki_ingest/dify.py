from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass


@dataclass(frozen=True)
class GeneratedFile:
    relative_path: str
    content: str


@dataclass(frozen=True)
class DifyWorkflowConfig:
    base_url: str
    api_key: str
    output_key: str = "text"
    user: str = "llm-wiki-ingest"
    timeout_seconds: int = 120
    max_input_chars: int = 6_000
    max_output_chars: int = 5_000
    chunk_overlap: int = 400
    max_chunks: int = 0
    retries: int = 2

    def __post_init__(self) -> None:
        if not self.base_url.strip():
            raise ValueError("Dify base_url is required")
        if not self.api_key.strip():
            raise ValueError("Dify api_key is required")
        if not 2_000 <= self.max_input_chars <= 8_000:
            raise ValueError("Dify max_input_chars must be between 2000 and 8000")
        if not 1 <= self.max_output_chars <= 5_000:
            raise ValueError("Dify max_output_chars must be between 1 and 5000")


def config_from_environment() -> DifyWorkflowConfig | None:
    base_url = os.environ.get("DIFY_BASE_URL", "").strip()
    api_key = os.environ.get("DIFY_API_KEY", "").strip()
    if not base_url and not api_key:
        return None
    if not base_url or not api_key:
        raise ValueError("DIFY_BASE_URL and DIFY_API_KEY must be configured together")
    return DifyWorkflowConfig(
        base_url=base_url,
        api_key=api_key,
        output_key=os.environ.get("DIFY_OUTPUT_KEY", "text"),
        user=os.environ.get("DIFY_USER", "llm-wiki-ingest"),
        timeout_seconds=int(os.environ.get("DIFY_TIMEOUT", "120")),
        max_input_chars=min(int(os.environ.get("DIFY_MAX_INPUT_CHARS", "6000")), 8_000),
        max_output_chars=min(int(os.environ.get("DIFY_MAX_OUTPUT_CHARS", "5000")), 5_000),
        chunk_overlap=int(os.environ.get("DIFY_CHUNK_OVERLAP", "400")),
        max_chunks=int(os.environ.get("DIFY_MAX_CHUNKS", "0")),
        retries=int(os.environ.get("DIFY_RETRIES", "2")),
    )


class DifyWorkflowGenerator:
    def __init__(self, config: DifyWorkflowConfig) -> None:
        self.config = config

    def split_source(self, source_text: str) -> list[str]:
        return split_text_chunks(
            source_text,
            chunk_chars=self.config.max_input_chars,
            chunk_overlap=self.config.chunk_overlap,
            max_chunks=self.config.max_chunks,
        )

    def generate_chunk_file(
        self,
        *,
        source_identity: str,
        source_slug: str,
        source_sha256: str,
        chunk_text: str,
        chunk_number: int,
        total_chunks: int,
        today: str,
    ) -> GeneratedFile:
        chunk_slug = f"{source_slug}--chunk-{chunk_number:04d}"
        relative_path = f"wiki/chunks/{source_slug}/chunk-{chunk_number:04d}.md"
        analysis = self._run_task(
            task="generate_chunk_page",
            source_identity=source_identity,
            content=chunk_text,
            chunk_number=chunk_number,
            total_chunks=total_chunks,
            source_summary_path=relative_path,
            today=today,
            output_limit=self.config.max_output_chars,
        )
        return GeneratedFile(
            relative_path,
            chunk_markdown(
                source_identity=source_identity,
                source_slug=source_slug,
                source_sha256=source_sha256,
                chunk_sha256=sha256_text(chunk_text),
                chunk_slug=chunk_slug,
                chunk_number=chunk_number,
                total_chunks=total_chunks,
                analysis=analysis,
                source_text=chunk_text,
                today=today,
            ),
        )

    def _run_task(
        self,
        *,
        task: str,
        source_identity: str,
        content: str,
        chunk_number: int,
        total_chunks: int,
        source_summary_path: str,
        today: str,
        output_limit: int,
    ) -> str:
        effective_output_limit = min(output_limit, self.config.max_output_chars)
        inputs = {
            "task": task,
            "source_identity": clip_text(source_identity, 500),
            "content": clip_text(content, self.config.max_input_chars),
            "chunk_number": str(chunk_number),
            "total_chunks": str(total_chunks),
            "source_summary_path": clip_text(source_summary_path, 500),
            "today": clip_text(today, 50),
            "output_limit": str(effective_output_limit),
        }
        payload = json.dumps(
            {"inputs": inputs, "response_mode": "blocking", "user": self.config.user},
            ensure_ascii=False,
        ).encode("utf-8")
        request = urllib.request.Request(
            workflow_url(self.config.base_url),
            data=payload,
            headers={
                "Authorization": f"Bearer {self.config.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        last_error: Exception | None = None
        for attempt in range(self.config.retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.config.timeout_seconds) as response:
                    body = json.loads(response.read().decode("utf-8"))
                return clip_text(extract_output(body, self.config.output_key), effective_output_limit)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, ValueError) as exc:
                last_error = exc
                if attempt >= self.config.retries:
                    break
                time.sleep(2 ** attempt)
        raise RuntimeError(f"Dify workflow request failed after retries: {last_error}") from last_error


def workflow_url(base_url: str) -> str:
    normalized = base_url.rstrip("/")
    if normalized.endswith("/workflows/run"):
        return normalized
    return f"{normalized}/workflows/run"


def extract_output(response: dict, output_key: str) -> str:
    data = response.get("data")
    if not isinstance(data, dict):
        raise ValueError("Dify response is missing `data`")
    if data.get("status") == "failed":
        raise RuntimeError(str(data.get("error") or "Dify workflow failed"))
    outputs = data.get("outputs")
    if not isinstance(outputs, dict):
        raise ValueError("Dify response is missing `data.outputs`")
    value = outputs.get(output_key)
    if value is None:
        raise KeyError(f"Dify output key not found: {output_key}")
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def clip_text(text: str, max_chars: int) -> str:
    text = text.strip()
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip()


def chunk_markdown(
    *,
    source_identity: str,
    source_slug: str,
    source_sha256: str,
    chunk_sha256: str,
    chunk_slug: str,
    chunk_number: int,
    total_chunks: int,
    analysis: str,
    source_text: str,
    today: str,
) -> str:
    safe_source = source_identity.replace('"', '\\"')
    clean_analysis = strip_markdown_fence(analysis)
    return "\n".join(
        [
            "---",
            "type: chunk",
            f'title: "{safe_source} - Chunk {chunk_number:04d}"',
            f"created: {today}",
            f"updated: {today}",
            "tags: []",
            f"related: [{source_slug}]",
            f'sources: ["{safe_source}"]',
            f'source_sha256: "{source_sha256}"',
            f'chunk_sha256: "{chunk_sha256}"',
            f'chunk_id: "{chunk_slug}"',
            f"chunk_number: {chunk_number}",
            f"total_chunks: {total_chunks}",
            "---",
            "",
            f"# {source_identity} - Chunk {chunk_number:04d}",
            "",
            f"- Source page: [[{source_slug}]]",
            f"- Position: {chunk_number} / {total_chunks}",
            "",
            "## Knowledge Extraction",
            "",
            clean_analysis,
            "",
            "## Extracted Source Text",
            "",
            source_text.strip(),
            "",
        ]
    )


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def strip_markdown_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        return "\n".join(lines[1:-1]).strip()
    return text


def split_text_chunks(text: str, *, chunk_chars: int, chunk_overlap: int, max_chunks: int = 0) -> list[str]:
    text = text.strip()
    if not text:
        return [""]
    if chunk_chars <= 0 or len(text) <= chunk_chars:
        return [text]

    chunks: list[str] = []
    start = 0
    overlap = max(0, min(chunk_overlap, chunk_chars // 2))
    while start < len(text):
        hard_end = min(len(text), start + chunk_chars)
        end = choose_chunk_end(text, start, hard_end, chunk_chars)
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(text) or (max_chunks and len(chunks) >= max_chunks):
            break
        start = max(end - overlap, start + 1)
    return chunks or [text[:chunk_chars]]


def choose_chunk_end(text: str, start: int, hard_end: int, chunk_chars: int) -> int:
    if hard_end >= len(text):
        return len(text)
    soft_floor = start + max(chunk_chars // 2, 1)
    candidates = [text.rfind(separator, soft_floor, hard_end) for separator in ("\n\n", "\n#", "\n", ". ")]
    best = max(candidates)
    return best + 1 if best > soft_floor else hard_end
