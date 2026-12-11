from __future__ import annotations

import hashlib
import html
import re
from html.parser import HTMLParser
from pathlib import Path


class TextHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self.skip_depth += 1
        if tag in {"p", "div", "section", "article", "br", "li", "h1", "h2", "h3", "h4"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self.skip_depth:
            self.skip_depth -= 1
        if tag in {"p", "div", "section", "article", "li"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip_depth:
            self.parts.append(data)

    def text(self) -> str:
        value = html.unescape("".join(self.parts))
        value = re.sub(r"[ \t]+", " ", value)
        value = re.sub(r"\n{3,}", "\n\n", value)
        return value.strip()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_file(raw_path: Path, kind: str) -> tuple[str, str]:
    suffix = raw_path.suffix.lower()
    resolved_kind = kind.lower()
    if resolved_kind in {"md", "markdown", "txt", "note"} or suffix in {".md", ".markdown", ".txt"}:
        text = raw_path.read_text(encoding="utf-8", errors="replace")
    elif resolved_kind == "html" or suffix in {".html", ".htm"}:
        parser = TextHTMLParser()
        parser.feed(raw_path.read_text(encoding="utf-8", errors="replace"))
        text = parser.text()
    elif resolved_kind == "pdf" or suffix == ".pdf":
        text = _extract_pdf_text(raw_path)
    else:
        text = raw_path.read_text(encoding="utf-8", errors="replace")
    title = _title_from_text(text) or raw_path.stem
    return title, text.strip() + "\n"


def _extract_pdf_text(path: Path) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception:
        return f"[PDF preserved but text extraction is unavailable: {path.name}]\n"
    reader = PdfReader(str(path))
    parts = []
    for page in reader.pages:
        parts.append(page.extract_text() or "")
    return "\n\n".join(parts)


def _title_from_text(text: str) -> str:
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for index, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                lines = lines[index + 1 :]
                break
    for line in lines:
        stripped = line.strip().strip("#").strip()
        if stripped:
            return stripped[:120]
    return ""
