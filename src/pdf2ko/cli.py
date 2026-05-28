"""Translate PDFs or Markdown files to Korean through a local LM Studio server."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import requests


DEFAULT_BASE_URL = "http://127.0.0.1:1234"
DEFAULT_MODEL = "google/gemma-4-e4b"


def load_markdown(path: Path, input_format: str) -> str:
    if input_format == "md":
        return path.read_text(encoding="utf-8")

    import pymupdf4llm

    return pymupdf4llm.to_markdown(str(path))


def strip_references(markdown: str) -> tuple[str, bool]:
    pattern = re.compile(
        r"(?im)^#{1,6}\s*(references|bibliography|works cited|literature cited|참고문헌)\s*$"
    )
    match = pattern.search(markdown)
    if not match:
        return markdown, False
    return markdown[: match.start()].rstrip() + "\n", True


def split_markdown(markdown: str, max_chars: int) -> list[str]:
    blocks = re.split(r"(\n{2,})", markdown)
    chunks: list[str] = []
    current = ""
    in_fence = False

    def push_current() -> None:
        nonlocal current
        if current.strip():
            chunks.append(current.strip() + "\n")
        current = ""

    for block in blocks:
        if block.startswith("\n"):
            candidate = current + block
        else:
            fence_count = len(re.findall(r"(^|\n)```", block))
            if fence_count % 2:
                in_fence = not in_fence
            candidate = current + block

        if len(candidate) > max_chars and current and not in_fence:
            push_current()
            candidate = block

        if len(candidate) > max_chars * 1.5 and not in_fence:
            for paragraph in split_long_block(candidate, max_chars):
                if paragraph.strip():
                    chunks.append(paragraph.strip() + "\n")
            current = ""
        else:
            current = candidate

    push_current()
    return chunks


def split_long_block(text: str, max_chars: int) -> list[str]:
    pieces: list[str] = []
    current = ""
    sentences = re.split(r"(?<=[.!?。！？])\s+", text)
    for sentence in sentences:
        if len(current) + len(sentence) + 1 > max_chars and current:
            pieces.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        pieces.append(current)
    return pieces


def heading_context(markdown: str, offset: int) -> str:
    before = markdown[:offset]
    headings = re.findall(r"(?m)^(#{1,4})\s+(.+)$", before)
    if not headings:
        return ""
    return " > ".join(text.strip() for _, text in headings[-4:])


def make_messages(chunk: str, section: str) -> list[dict[str, str]]:
    system = (
        "You are a careful technical translator. Translate the user's Markdown from English to Korean. "
        "Preserve Markdown structure, headings, lists, tables, links, code fences, inline code, equations, "
        "numbers, citations, and file paths. Do not add commentary. Keep technical terms consistent. Return "
        "Korean translation only. Preserve the same paragraph and block order as much as possible."
    )
    context = f"Current section path: {section}\n\n" if section else ""
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": context + chunk},
    ]


def call_lmstudio(
    base_url: str,
    model: str,
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int,
    retries: int,
) -> str:
    url = base_url.rstrip("/") + "/v1/chat/completions"
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            response = requests.post(url, json=payload, timeout=600)
            response.raise_for_status()
            data = response.json()
            return data["choices"][0]["message"]["content"].strip()
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"LM Studio request failed: {last_error}")


def split_display_blocks(markdown: str) -> list[str]:
    return [block.strip() for block in re.split(r"\n{2,}", markdown) if block.strip()]


def interleave_source_translation(source: str, translation: str) -> str:
    source_blocks = split_display_blocks(source)
    translation_blocks = split_display_blocks(translation)
    if not source_blocks or not translation_blocks:
        return source.strip() + "\n\n" + translation.strip()

    paired: list[str] = []
    for index, source_block in enumerate(source_blocks):
        paired.append(source_block)
        if index < len(translation_blocks):
            paired.append(translation_blocks[index])

    if len(translation_blocks) > len(source_blocks):
        paired.extend(translation_blocks[len(source_blocks) :])

    return "\n\n".join(paired)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pdf2ko",
        description="Convert a PDF or Markdown file to Korean Markdown with local LM Studio.",
    )
    parser.add_argument("input", help="PDF or Markdown input file.")
    parser.add_argument("-o", "--output", help="Output Markdown path. Defaults to INPUT.ko.md.")
    parser.add_argument("--format", choices=["auto", "pdf", "md"], default="auto")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--chunk-chars", type=int, default=3200)
    parser.add_argument("--max-tokens", type=int, default=1800)
    parser.add_argument("--temperature", type=float, default=0.1)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument(
        "--ko-only",
        action="store_true",
        help="Write only Korean translation instead of interleaving source and Korean blocks.",
    )
    parser.add_argument("--save-source-md", help="Save extracted source Markdown before translation.")
    parser.add_argument("--max-chunks", type=int, help="Translate only the first N chunks, useful for testing.")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    input_path = Path(args.input).expanduser()
    if not input_path.is_file():
        parser.error(f"input file not found: {input_path}")

    input_format = args.format
    if input_format == "auto":
        input_format = "md" if input_path.suffix.lower() in {".md", ".markdown"} else "pdf"

    output_path = Path(args.output).expanduser() if args.output else input_path.with_suffix(".ko.md")
    partial_path = output_path.with_suffix(output_path.suffix + ".partial")

    print(f"[pdf2ko] loading {input_path}", file=sys.stderr)
    markdown = load_markdown(input_path, input_format)
    markdown, removed_references = strip_references(markdown)
    if removed_references:
        print("[pdf2ko] skipped references section", file=sys.stderr)

    if args.save_source_md:
        Path(args.save_source_md).expanduser().write_text(markdown, encoding="utf-8")

    chunks = split_markdown(markdown, args.chunk_chars)
    if args.max_chunks:
        chunks = chunks[: args.max_chunks]

    print(
        f"[pdf2ko] translating {len(chunks)} chunks with {args.model} at {args.base_url}",
        file=sys.stderr,
    )

    translated: list[str] = []
    offset = 0
    for index, chunk in enumerate(chunks, start=1):
        section = heading_context(markdown, offset)
        print(f"[pdf2ko] chunk {index}/{len(chunks)} ({len(chunk)} chars)", file=sys.stderr)
        messages = make_messages(chunk, section)
        ko = call_lmstudio(
            args.base_url,
            args.model,
            messages,
            args.temperature,
            args.max_tokens,
            args.retries,
        )
        translated.append(ko if args.ko_only else interleave_source_translation(chunk, ko))
        partial_path.write_text("\n\n".join(translated) + "\n", encoding="utf-8")
        offset += len(chunk)

    output_path.write_text("\n\n".join(translated) + "\n", encoding="utf-8")
    if partial_path.exists():
        partial_path.unlink()

    meta = {
        "input": str(input_path),
        "output": str(output_path),
        "model": args.model,
        "chunks": len(chunks),
        "chunk_chars": args.chunk_chars,
        "max_tokens": args.max_tokens,
        "references_removed": removed_references,
        "output_mode": "ko-only" if args.ko_only else "interleaved",
    }
    output_path.with_suffix(output_path.suffix + ".meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"[pdf2ko] wrote {output_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
