from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


FILE_BLOCK_RE = re.compile(r"---FILE:\s*([^\n-][^\n]*?)\s*---\n(.*?)(?:\n---END FILE---|\Z)", re.DOTALL)
ALLOWED_WIKI_PREFIXES = (
    "wiki/sources/",
    "wiki/entities/",
    "wiki/concepts/",
    "wiki/queries/",
    "wiki/comparisons/",
    "wiki/synthesis/",
)
ALLOWED_WIKI_FILES = {"wiki/index.md", "wiki/log.md", "wiki/overview.md"}


@dataclass(frozen=True)
class GeneratedFile:
    relative_path: str
    content: str


@dataclass(frozen=True)
class LocalLlmConfig:
    model_path: Path
    max_source_chars: int = 60_000
    analysis_tokens: int = 1024
    generation_tokens: int = 4096
    temperature: float = 0.2
    reasoning: str = "low"


class LocalGptOssGenerator:
    def __init__(self, config: LocalLlmConfig) -> None:
        self.config = config
        self._pipe = None

    @property
    def pipe(self):  # type: ignore[no-untyped-def]
        if self._pipe is None:
            from transformers import pipeline

            self._pipe = pipeline(
                "text-generation",
                model=str(self.config.model_path),
                torch_dtype="auto",
                device_map="auto",
            )
        return self._pipe

    def generate_text(self, messages: list[dict[str, str]], max_new_tokens: int) -> str:
        outputs = self.pipe(
            messages,
            max_new_tokens=max_new_tokens,
            do_sample=self.config.temperature > 0,
            temperature=self.config.temperature if self.config.temperature > 0 else None,
        )
        generated = outputs[0].get("generated_text")
        if isinstance(generated, list):
            last = generated[-1]
            if isinstance(last, dict):
                return str(last.get("content", "")).strip()
            return str(last).strip()
        if isinstance(generated, str):
            # Some pipelines return prompt+completion as a string. Keep the tail after
            # the last assistant marker if present, otherwise return it whole.
            for marker in ("assistant\n", "<|assistant|>"):
                if marker in generated:
                    return generated.rsplit(marker, 1)[-1].strip()
            return generated.strip()
        return str(generated or "").strip()

    def analyze_source(
        self,
        *,
        schema: str,
        purpose: str,
        source_identity: str,
        source_text: str,
    ) -> str:
        clipped = source_text[: self.config.max_source_chars]
        messages = [
            {
                "role": "system",
                "content": (
                    "You are an LLM Wiki research analyst. Reasoning: "
                    f"{self.config.reasoning}. Do not reveal chain-of-thought. "
                    "Return concise structured analysis only."
                ),
            },
            {
                "role": "user",
                "content": "\n".join(
                    [
                        "Analyze this source for an LLM Wiki ingest pipeline.",
                        "",
                        f"Source file: {source_identity}",
                        "",
                        "Project purpose:",
                        purpose,
                        "",
                        "Project schema:",
                        schema,
                        "",
                        "Return these sections:",
                        "## Source Summary",
                        "## Key Entities",
                        "## Key Concepts",
                        "## Relationships",
                        "## Suggested Wiki Pages",
                        "",
                        "Source text:",
                        clipped,
                    ]
                ),
            },
        ]
        return self.generate_text(messages, self.config.analysis_tokens)

    def generate_files(
        self,
        *,
        schema: str,
        purpose: str,
        index: str,
        overview: str,
        source_identity: str,
        source_summary_path: str,
        source_text: str,
        analysis: str,
        today: str,
    ) -> list[GeneratedFile]:
        clipped = source_text[: self.config.max_source_chars]
        messages = [
            {
                "role": "system",
                "content": (
                    "You are a wiki maintainer implementing the LLM Wiki method. "
                    f"Reasoning: {self.config.reasoning}. Do not reveal chain-of-thought. "
                    "Output only FILE blocks. No preamble."
                ),
            },
            {
                "role": "user",
                "content": build_generation_prompt(
                    schema=schema,
                    purpose=purpose,
                    index=index,
                    overview=overview,
                    source_identity=source_identity,
                    source_summary_path=source_summary_path,
                    source_text=clipped,
                    analysis=analysis,
                    today=today,
                ),
            },
        ]
        raw = self.generate_text(messages, self.config.generation_tokens)
        return parse_file_blocks(raw)


def build_generation_prompt(
    *,
    schema: str,
    purpose: str,
    index: str,
    overview: str,
    source_identity: str,
    source_summary_path: str,
    source_text: str,
    analysis: str,
    today: str,
) -> str:
    return "\n".join(
        [
            "Generate LLM Wiki files for the source below.",
            "",
            "IMPORTANT OUTPUT FORMAT:",
            "Each file MUST be emitted exactly as:",
            "---FILE: wiki/path/file.md---",
            "(complete Markdown file content with YAML frontmatter)",
            "---END FILE---",
            "",
            "Do not output anything outside FILE blocks.",
            "",
            "Required files:",
            f"1. Source summary at exactly `{source_summary_path}`.",
            "2. Entity pages under `wiki/entities/` for important named things.",
            "3. Concept pages under `wiki/concepts/` for important ideas, methods, mechanisms, and standards.",
            "4. Complete updated `wiki/index.md` grouped by type.",
            "5. A `wiki/log.md` entry or complete file including today's ingest entry.",
            "6. Complete updated `wiki/overview.md`.",
            "",
            "Frontmatter rules:",
            "- First line must be `---`.",
            "- Required keys: type, title, created, updated, tags, related, sources.",
            f"- Use today's date `{today}` for created/updated and log entries.",
            f"- Every generated page derived from this source must include `sources: [\"{source_identity}\"]`.",
            "- Use [[wikilink]] syntax in the body only; related uses bare slugs.",
            "- Use kebab-case filenames and slugs; preserve proper nouns where useful.",
            "",
            "Project purpose:",
            purpose,
            "",
            "Project schema:",
            schema,
            "",
            "Current wiki/index.md:",
            index,
            "",
            "Current wiki/overview.md:",
            overview,
            "",
            "Stage 1 analysis:",
            analysis,
            "",
            f"Source file: {source_identity}",
            "Source text:",
            source_text,
        ]
    )


def parse_file_blocks(text: str) -> list[GeneratedFile]:
    files: list[GeneratedFile] = []
    for match in FILE_BLOCK_RE.finditer(text):
        rel = normalize_generated_path(match.group(1).strip())
        content = match.group(2).strip()
        if not rel or not content:
            continue
        if not is_allowed_wiki_path(rel):
            continue
        files.append(GeneratedFile(rel, content + "\n"))
    return files


def normalize_generated_path(path: str) -> str:
    path = path.strip().strip("`").replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def is_allowed_wiki_path(path: str) -> bool:
    if path in ALLOWED_WIKI_FILES:
        return True
    if not path.endswith(".md"):
        return False
    return any(path.startswith(prefix) for prefix in ALLOWED_WIKI_PREFIXES)
