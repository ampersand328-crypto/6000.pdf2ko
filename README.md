# pdf2ko

Translate PDF papers into Korean Markdown with a local LM Studio model.

The default output interleaves the original English and Korean translation, so it is useful for reading, studying, and checking the translation.

```markdown
English paragraph.

Korean translation.

Next English paragraph.

Next Korean translation.
```

`References`, `Bibliography`, `Works Cited`, and `참고문헌` sections are skipped automatically.

## Requirements

- macOS
- Python 3.10 or newer
- LM Studio running a local OpenAI-compatible server
- A loaded chat model in LM Studio

This project does not require OpenAI, Anthropic, Google, Azure, or any other external API. The default endpoint is local:

```text
http://127.0.0.1:1234
```

## Install On A Mac

Install with `uv`:

```bash
brew install uv
uv tool install git+https://github.com/ampersand328-crypto/6000.pdf2ko.git
```

If `pdf2ko` is not found after installation, add the uv tool directory to your shell:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zprofile
```

Open a new terminal and check:

```bash
pdf2ko --help
```

## LM Studio Setup

1. Open LM Studio.
2. Load a chat model.
3. Start the local server.
4. Use the OpenAI-compatible endpoint.

The defaults are:

```text
Base URL: http://127.0.0.1:1234
Model: google/gemma-4-e4b
```

You can check loaded models with:

```bash
curl http://127.0.0.1:1234/v1/models
```

## Usage

Translate a PDF:

```bash
pdf2ko "paper.pdf"
```

This writes:

```text
paper.ko.md
```

Extract cleaned Markdown without translating:

```bash
pdf2md "paper.pdf"
```

References are removed by default. Keep them when needed:

```bash
pdf2md "paper.pdf" --with-references
pdf2ko "paper.pdf" --with-references
```

Choose the output path:

```bash
pdf2ko "paper.pdf" -o "paper.ko.md"
```

Save the extracted source Markdown too:

```bash
pdf2ko "paper.pdf" -o "paper.ko.md" --save-source-md "paper.source.md"
```

Translate only the first few chunks for a quick test:

```bash
pdf2ko "paper.pdf" -o "paper.test.md" --max-chunks 3
```

Use slower layout-aware Markdown extraction when structure matters more than speed:

```bash
pdf2ko "paper.pdf" --pdf-extractor layout
```

Write only Korean, without interleaving English:

```bash
pdf2ko "paper.pdf" -o "paper.ko-only.md" --ko-only
```

Translate an existing Markdown file:

```bash
pdf2ko "paper.md" --format md -o "paper.ko.md"
```

## Change Model Or Server

Use another LM Studio model:

```bash
pdf2ko "paper.pdf" --model "google/gemma-4-e2b"
```

Translate chunks in parallel with multiple loaded local models:

```bash
pdf2ko "paper.pdf" \
  --models "google/gemma-4-e4b,google/gemma-4-e2b,mlx-community/gemma-4-e4b-it"
```

With three models, chunks are processed as `1,2,3`, then `4,5,6`, while the output keeps the original chunk order.

If LM Studio has the same base model loaded as `MODEL`, `MODEL:2`, `MODEL:3`, and `MODEL:4`, use the short multi-model flags:

```bash
pdf2ko "paper.pdf" -mm    # MODEL, MODEL:2
pdf2ko "paper.pdf" -mmm   # MODEL, MODEL:2, MODEL:3
pdf2ko "paper.pdf" -mmmm  # MODEL, MODEL:2, MODEL:3, MODEL:4
```

Use another server address:

```bash
pdf2ko "paper.pdf" --base-url "http://127.0.0.1:1234"
```

Use both:

```bash
pdf2ko "paper.pdf" \
  --base-url "http://127.0.0.1:1234" \
  --model "google/gemma-4-e4b"
```

## Context Length

For a model with a 4096 context length, the defaults are intentionally conservative:

```text
--chunk-chars 3200
--max-tokens 1800
```

If translations get cut off, reduce both values:

```bash
pdf2ko "paper.pdf" -o "paper.ko.md" \
  --chunk-chars 2200 \
  --max-tokens 1400
```

If you use a model with a larger context window, you can raise them:

```bash
pdf2ko "paper.pdf" -o "paper.ko.md" \
  --chunk-chars 5000 \
  --max-tokens 2500
```

## Output Files

For `paper.pdf`, the default output is:

```text
paper.ko.md
paper.ko.md.meta.json
```

During translation, a partial file is also written:

```text
paper.ko.md.partial
```

If the run is interrupted, this partial file may contain the translated chunks completed so far.

## Notes

- PDF extraction defaults to fast block-based PyMuPDF text extraction.
- Slower layout-aware PDF extraction is available with `--pdf-extractor layout`.
- Translation is handled by your local LM Studio server.
- The tool sends one chunk at a time to the local model.
- The default output keeps English and Korean paragraphs interleaved for comparison.
- Reference sections are removed before translation.
