from __future__ import annotations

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

    def analyze_source(
        self,
        *,
        source_identity: str,
        source_text: str,
    ) -> str:
        chunks = split_text_chunks(
            source_text,
            chunk_chars=self.config.max_input_chars,
            chunk_overlap=self.config.chunk_overlap,
            max_chunks=self.config.max_chunks,
        )
        analyses = [
            self._run_task(
                task="analyze_chunk",
                source_identity=source_identity,
                content=chunk,
                chunk_number=index,
                total_chunks=len(chunks),
                output_limit=min(
                    self.config.max_output_chars,
                    max(500, self.config.max_input_chars // 3),
                    1_500,
                ),
            )
            for index, chunk in enumerate(chunks, start=1)
        ]
        return self._reduce_analyses(source_identity, analyses)

    def generate_files(
        self,
        *,
        source_identity: str,
        source_summary_path: str,
        analysis: str,
        today: str,
    ) -> list[GeneratedFile]:
        output = self._run_task(
            task="generate_source_page",
            source_identity=source_identity,
            content=analysis,
            source_summary_path=source_summary_path,
            today=today,
            output_limit=self.config.max_output_chars,
        )
        return [GeneratedFile(source_summary_path, normalize_source_page(output, source_identity, today))]

    def _reduce_analyses(self, source_identity: str, analyses: list[str]) -> str:
        current = [item.strip() for item in analyses if item.strip()]
        if not current:
            return ""
        while len(current) > 1:
            batches = pack_text_batches(current, self.config.max_input_chars)
            current = [
                self._run_task(
                    task="synthesize_analysis",
                    source_identity=source_identity,
                    content=batch,
                    chunk_number=index,
                    total_chunks=len(batches),
                    output_limit=min(
                        self.config.max_output_chars,
                        max(500, self.config.max_input_chars // 2),
                        2_500,
                    ),
                )
                for index, batch in enumerate(batches, start=1)
            ]
        return current[0]

    def _run_task(
        self,
        *,
        task: str,
        source_identity: str,
        content: str,
        chunk_number: int = 1,
        total_chunks: int = 1,
        source_summary_path: str = "",
        today: str = "",
        output_limit: int | None = None,
    ) -> str:
        effective_output_limit = min(
            output_limit or self.config.max_output_chars,
            self.config.max_output_chars,
        )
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
            {
                "inputs": inputs,
                "response_mode": "blocking",
                "user": self.config.user,
            },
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


def pack_text_batches(items: list[str], max_chars: int) -> list[str]:
    batches: list[str] = []
    current: list[str] = []
    current_size = 0
    for item in items:
        item = clip_text(item, max_chars)
        extra = len(item) + (2 if current else 0)
        if current and current_size + extra > max_chars:
            batches.append("\n\n".join(current))
            current = []
            current_size = 0
        current.append(item)
        current_size += len(item) + (2 if len(current) > 1 else 0)
    if current:
        batches.append("\n\n".join(current))
    return batches


def normalize_source_page(content: str, source_identity: str, today: str) -> str:
    content = content.strip()
    if content.startswith("---"):
        return content + "\n"
    safe_title = source_identity.replace('"', '\\"')
    return "\n".join(
        [
            "---",
            "type: source",
            f'title: "Source: {safe_title}"',
            f"created: {today}",
            f"updated: {today}",
            "tags: []",
            "related: []",
            f'sources: ["{safe_title}"]',
            "---",
            "",
            f"# Source: {source_identity}",
            "",
            content,
            "",
        ]
    )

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

