"""Translate PDFs or Markdown files to Korean through a local LM Studio server."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import re
import sys
import time
from pathlib import Path

import requests


DEFAULT_BASE_URL = "http://127.0.0.1:1234"
DEFAULT_MODEL = "google/gemma-4-e4b"
COMPOUND_LINE_BREAK_SUFFIXES = {
    "based",
    "built",
    "centered",
    "computer",
    "driven",
    "fitted",
    "initiative",
    "parameter",
    "ready",
    "stage",
    "week",
}


def load_markdown(path: Path, input_format: str, pdf_extractor: str) -> str:
    if input_format == "md":
        return path.read_text(encoding="utf-8")

    if pdf_extractor == "fast":
        return load_pdf_text_fast(path)

    import pymupdf4llm

    return pymupdf4llm.to_markdown(str(path))


def load_pdf_text_fast(path: Path) -> str:
    import fitz

    doc = fitz.open(path)
    candidates: list[tuple[str, float, float, float]] = []
    repeated_margin_keys: Counter[str] = Counter()

    for page in doc:
        page_height = page.rect.height
        for block in page.get_text("blocks", sort=False):
            _x0, y0, _x1, y1, text, *_ = block
            normalized = normalize_pdf_block_text(text)
            if not normalized:
                continue
            candidates.append((normalized, y0, y1, page_height))
            if is_margin_block(y0, y1, page_height):
                repeated_margin_keys[dedupe_key(normalized)] += 1

    blocks: list[str] = []
    for normalized, y0, y1, page_height in candidates:
        if should_skip_pdf_block(normalized, y0, y1, page_height):
            continue
        if is_margin_block(y0, y1, page_height) and repeated_margin_keys[dedupe_key(normalized)] > 1:
            continue
        blocks.append(normalized)
    return "\n\n".join(blocks) + "\n"


def should_skip_pdf_block(text: str, y0: float, y1: float, page_height: float) -> bool:
    normalized = dedupe_key(text)
    if not normalized:
        return True

    if y1 < page_height * 0.1 and re.search(r"\bchi\s*[’']?\d{2}\b", normalized):
        return True
    if normalized.startswith("this work is licensed under"):
        return True
    if normalized.startswith("acm reference format:"):
        return True
    if "copyright held by the owner/author" in normalized:
        return True
    if "acm isbn" in normalized and "doi.org" in normalized:
        return True
    return False


def is_margin_block(y0: float, y1: float, page_height: float) -> bool:
    return y1 < page_height * 0.1 or y0 > page_height * 0.9


def dedupe_key(text: str) -> str:
    return " ".join(text.casefold().split())


def normalize_pdf_block_text(text: str) -> str:
    text = text.replace("\u2010", "-").replace("\u2011", "-")
    text = re.sub(r"\u00ad\s*\n\s*", "", text)
    text = text.replace("\u00ad", "")
    text = re.sub(r"([A-Za-z]+)-\s*\n\s*([A-Za-z]+)", fix_hyphenated_line_break, text)
    text = re.sub(r"[ \t]*\n[ \t]*", " ", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def fix_hyphenated_line_break(match: re.Match[str]) -> str:
    left, right = match.groups()
    if left.lower().endswith("ly"):
        return f"{left} {right}"
    if right[:1].isupper() or right.lower() in COMPOUND_LINE_BREAK_SUFFIXES:
        return f"{left}-{right}"
    return f"{left}{right}"


def strip_references(markdown: str) -> tuple[str, bool]:
    pattern = re.compile(
        r"(?im)^(?:#{1,6}\s*)?(references|bibliography|works cited|literature cited|참고문헌)\s*$"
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


def parse_model_list(model: str, models: str | None) -> list[str]:
    if not models:
        return [model]

    parsed = [item.strip() for item in models.split(",") if item.strip()]
    if not parsed:
        raise ValueError("--models must contain at least one model name")
    return parsed


def fetch_loaded_models(base_url: str) -> list[str]:
    url = base_url.rstrip("/") + "/v1/models"
    response = requests.get(url, timeout=10)
    response.raise_for_status()
    data = response.json()
    return [item["id"] for item in data.get("data", []) if "id" in item]


def resolve_multi_models(base_url: str, model: str, count: int) -> list[str]:
    loaded_models = fetch_loaded_models(base_url)
    loaded_set = set(loaded_models)
    requested = [model] + [f"{model}:{index}" for index in range(2, count + 1)]
    missing = [item for item in requested if item not in loaded_set]
    if missing:
        available = ", ".join(loaded_models) if loaded_models else "none"
        raise ValueError(
            f"requested {count} models but missing: {', '.join(missing)}. "
            f"Loaded models: {available}"
        )
    return requested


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


def translate_chunk(
    *,
    index: int,
    total: int,
    chunk: str,
    section: str,
    model: str,
    base_url: str,
    temperature: float,
    max_tokens: int,
    retries: int,
    ko_only: bool,
) -> tuple[int, str, str, float]:
    started = time.perf_counter()
    print(
        f"[pdf2ko] chunk {index + 1}/{total} ({len(chunk)} chars) -> {model}",
        file=sys.stderr,
    )
    messages = make_messages(chunk, section)
    ko = call_lmstudio(
        base_url,
        model,
        messages,
        temperature,
        max_tokens,
        retries,
    )
    rendered = ko if ko_only else interleave_source_translation(chunk, ko)
    return index, rendered, model, time.perf_counter() - started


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
    parser.add_argument(
        "--pdf-extractor",
        choices=["fast", "layout"],
        default="fast",
        help=(
            "PDF extraction mode. fast uses block-based PyMuPDF text extraction; "
            "layout uses slower pymupdf4llm Markdown extraction."
        ),
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument(
        "--models",
        help=(
            "Comma-separated model names for parallel chunk translation. "
            "Chunks are assigned in batches, preserving output order."
        ),
    )
    parser.add_argument(
        "-mm",
        dest="multi_model_count",
        action="store_const",
        const=2,
        help="Use MODEL and MODEL:2 from the loaded LM Studio models.",
    )
    parser.add_argument(
        "-mmm",
        dest="multi_model_count",
        action="store_const",
        const=3,
        help="Use MODEL through MODEL:3 from the loaded LM Studio models.",
    )
    parser.add_argument(
        "-mmmm",
        dest="multi_model_count",
        action="store_const",
        const=4,
        help="Use MODEL through MODEL:4 from the loaded LM Studio models.",
    )
    parser.add_argument("--chunk-chars", type=int, default=3200)
    parser.add_argument("--max-tokens", type=int, default=1800)
    parser.add_argument("--temperature", type=float, default=0.1)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument(
        "--with-references",
        action="store_true",
        help="Keep references/bibliography sections instead of removing them.",
    )
    parser.add_argument(
        "--ko-only",
        action="store_true",
        help="Write only Korean translation instead of interleaving source and Korean blocks.",
    )
    parser.add_argument("--save-source-md", help="Save extracted source Markdown before translation.")
    parser.add_argument("--max-chunks", type=int, help="Translate only the first N chunks, useful for testing.")
    return parser


def build_extract_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pdf2md",
        description="Convert a PDF or Markdown file to cleaned Markdown without translating.",
    )
    parser.add_argument("input", help="PDF or Markdown input file.")
    parser.add_argument("-o", "--output", help="Output Markdown path. Defaults to INPUT.md.")
    parser.add_argument("--format", choices=["auto", "pdf", "md"], default="auto")
    parser.add_argument(
        "--pdf-extractor",
        choices=["fast", "layout"],
        default="fast",
        help=(
            "PDF extraction mode. fast uses block-based PyMuPDF text extraction; "
            "layout uses slower pymupdf4llm Markdown extraction."
        ),
    )
    parser.add_argument(
        "--with-references",
        action="store_true",
        help="Keep references/bibliography sections instead of removing them.",
    )
    return parser


def extract_main() -> int:
    parser = build_extract_parser()
    args = parser.parse_args()

    input_path = Path(args.input).expanduser()
    if not input_path.is_file():
        parser.error(f"input file not found: {input_path}")

    input_format = args.format
    if input_format == "auto":
        input_format = "md" if input_path.suffix.lower() in {".md", ".markdown"} else "pdf"

    output_path = Path(args.output).expanduser() if args.output else input_path.with_suffix(".md")
    extractor_label = args.pdf_extractor if input_format == "pdf" else input_format
    print(f"[pdf2md] loading {input_path} ({extractor_label})", file=sys.stderr)
    load_started = time.perf_counter()
    markdown = load_markdown(input_path, input_format, args.pdf_extractor)
    print(
        f"[pdf2md] extracted {len(markdown):,} chars in {time.perf_counter() - load_started:.1f}s",
        file=sys.stderr,
    )

    if not args.with_references:
        markdown, removed_references = strip_references(markdown)
        if removed_references:
            print("[pdf2md] skipped references section", file=sys.stderr)

    output_path.write_text(markdown, encoding="utf-8")
    print(f"[pdf2md] wrote {output_path}", file=sys.stderr)
    return 0


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    input_path = Path(args.input).expanduser()
    if not input_path.is_file():
        parser.error(f"input file not found: {input_path}")

    input_format = args.format
    if input_format == "auto":
        input_format = "md" if input_path.suffix.lower() in {".md", ".markdown"} else "pdf"
    try:
        if args.models and args.multi_model_count:
            raise ValueError("use either --models or -mm/-mmm/-mmmm, not both")
        if args.multi_model_count:
            models = resolve_multi_models(args.base_url, args.model, args.multi_model_count)
        else:
            models = parse_model_list(args.model, args.models)
    except ValueError as exc:
        parser.error(str(exc))

    output_path = Path(args.output).expanduser() if args.output else input_path.with_suffix(".ko.md")
    partial_path = output_path.with_suffix(output_path.suffix + ".partial")

    extractor_label = args.pdf_extractor if input_format == "pdf" else input_format
    print(f"[pdf2ko] loading {input_path} ({extractor_label})", file=sys.stderr)
    load_started = time.perf_counter()
    markdown = load_markdown(input_path, input_format, args.pdf_extractor)
    print(
        f"[pdf2ko] extracted {len(markdown):,} chars in {time.perf_counter() - load_started:.1f}s",
        file=sys.stderr,
    )
    removed_references = False
    if not args.with_references:
        markdown, removed_references = strip_references(markdown)
        if removed_references:
            print("[pdf2ko] skipped references section", file=sys.stderr)

    if args.save_source_md:
        Path(args.save_source_md).expanduser().write_text(markdown, encoding="utf-8")

    chunks = split_markdown(markdown, args.chunk_chars)
    if args.max_chunks:
        chunks = chunks[: args.max_chunks]

    sections: list[str] = []
    offset = 0
    for chunk in chunks:
        sections.append(heading_context(markdown, offset))
        offset += len(chunk)

    model_label = ", ".join(models)
    print(
        f"[pdf2ko] translating {len(chunks)} chunks with {model_label} at {args.base_url}",
        file=sys.stderr,
    )

    translated: list[str | None] = [None] * len(chunks)
    max_workers = min(len(models), len(chunks)) or 1
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for batch_start in range(0, len(chunks), len(models)):
            batch_end = min(batch_start + len(models), len(chunks))
            futures = []
            for batch_position, chunk_index in enumerate(range(batch_start, batch_end)):
                futures.append(
                    executor.submit(
                        translate_chunk,
                        index=chunk_index,
                        total=len(chunks),
                        chunk=chunks[chunk_index],
                        section=sections[chunk_index],
                        model=models[batch_position],
                        base_url=args.base_url,
                        temperature=args.temperature,
                        max_tokens=args.max_tokens,
                        retries=args.retries,
                        ko_only=args.ko_only,
                    )
                )

            for future in as_completed(futures):
                index, rendered, model, elapsed = future.result()
                translated[index] = rendered
                print(
                    f"[pdf2ko] chunk {index + 1}/{len(chunks)} done by {model} in {elapsed:.1f}s",
                    file=sys.stderr,
                )

            completed = [item for item in translated[:batch_end] if item is not None]
            partial_path.write_text("\n\n".join(completed) + "\n", encoding="utf-8")

    output_path.write_text("\n\n".join(item for item in translated if item is not None) + "\n", encoding="utf-8")
    if partial_path.exists():
        partial_path.unlink()

    meta = {
        "input": str(input_path),
        "output": str(output_path),
        "model": args.model,
        "models": models,
        "chunks": len(chunks),
        "chunk_chars": args.chunk_chars,
        "max_tokens": args.max_tokens,
        "pdf_extractor": args.pdf_extractor if input_format == "pdf" else None,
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
