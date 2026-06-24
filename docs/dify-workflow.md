# Dify Workflow for LLM Wiki

## Start Variables

Create these text variables in the Start node:

```text
task
source_identity
content
chunk_number
total_chunks
source_summary_path
today
output_limit
```

Add a condition node that routes by `task`.

## analyze_chunk

Use a DeepSeek LLM node with this prompt:

```text
You analyze one chunk of a technical document for an LLM Wiki.

Source: {{source_identity}}
Chunk: {{chunk_number}} / {{total_chunks}}
Maximum output length: {{output_limit}} characters.

Return concise Markdown with:
- chunk summary
- important entities
- important concepts
- relationships
- suggested [[wikilink-slugs]]

Do not repeat the source text. Do not exceed the output limit.

Document chunk:
{{content}}
```

## synthesize_analysis

Use a DeepSeek LLM node with this prompt:

```text
Merge the supplied chunk analyses into one deduplicated document analysis.

Source: {{source_identity}}
Maximum output length: {{output_limit}} characters.

Return concise Markdown with:
- source summary
- key entities
- key concepts
- important relationships
- recommended [[wikilink-slugs]]

Preserve coverage from the beginning and end of the supplied analyses.
Do not exceed the output limit.

Chunk analyses:
{{content}}
```

## generate_source_page

Use a DeepSeek LLM node with this prompt:

```text
Generate one standard Markdown source page for an LLM Wiki.

Source: {{source_identity}}
Target path: {{source_summary_path}}
Date: {{today}}
Maximum output length: {{output_limit}} characters.

Requirements:
- Output Markdown only.
- Include a concise source summary.
- Include key entities, concepts, and relationships.
- Use [[kebab-case-wikilinks]] in the body.
- Do not include the complete original document.
- Do not exceed the output limit.

Document analysis:
{{content}}
```

The project adds YAML frontmatter if the node returns body-only Markdown.

## End Output

Each branch must return its LLM result through an End output variable named:

```text
text
```

Publish the Workflow before calling its API.
