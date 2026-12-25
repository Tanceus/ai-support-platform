"""Turn uploaded files into text blocks. Runs in a separate process: see `parse_isolated`."""

import asyncio
import csv
import io
import json
import re
import sys
import unicodedata
import zipfile
from dataclasses import asdict, dataclass
from typing import Any

MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 500
MAX_ROWS = 50_000
MAX_EXPANDED = 200 * 1024 * 1024
MAX_TEXT = 5_000_000
PARSE_SECONDS = 60
PARSE_MEMORY = 1024 * 1024 * 1024

MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "txt": "text/plain",
    "md": "text/markdown",
    "html": "text/html",
    "csv": "text/csv",
}


class ParseError(Exception):
    """Expected failure with a reason that is safe to show to an administrator."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass
class Block:
    text: str
    heading: str | None = None
    page: int | None = None


def detect_kind(name: str, data: bytes) -> str:
    """Trust the content, and require the extension to agree with it."""
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    kind = {"htm": "html", "markdown": "md"}.get(extension, extension)
    if kind not in MEDIA_TYPES:
        raise ParseError("unsupported_type", "Use PDF, DOCX, TXT, MD, HTML or CSV.")
    if not data:
        raise ParseError("empty_file", "The file is empty.")
    is_pdf, is_zip = data[:1024].lstrip().startswith(b"%PDF-"), data.startswith(b"PK\x03\x04")
    mismatch = ParseError("type_mismatch", f"The content is not a valid {kind.upper()} file.")
    if (kind == "pdf") != is_pdf or (kind == "docx") != is_zip:
        raise mismatch
    if kind == "docx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if "word/document.xml" not in z.namelist():
                    raise mismatch
        except zipfile.BadZipFile as exc:
            raise mismatch from exc
    elif kind != "pdf" and b"\x00" in data:
        raise mismatch
    return kind


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    # Invisible characters can hide instructions from people while a model still reads them.
    text = "".join(
        c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cn")
    )
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\s*\n\s*", "\n", text).strip()


def _paragraphs(text: str) -> list[str]:
    return [p for p in (clean(p) for p in re.split(r"\n\s*\n", text.replace("\r\n", "\n"))) if p]


class _Headings:
    def __init__(self) -> None:
        self.stack: list[tuple[int, str]] = []

    def push(self, level: int, title: str) -> None:
        self.stack = [h for h in self.stack if h[0] < level]
        self.stack.append((level, clean(title)[:200]))

    @property
    def path(self) -> str | None:
        return " > ".join(t for _, t in self.stack) or None


def _pdf(data: bytes) -> list[Block]:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ParseError("encrypted", "Remove the password from this PDF and upload it again.")
        if len(reader.pages) > MAX_PAGES:
            raise ParseError("too_many_pages", f"The limit is {MAX_PAGES} pages.")
        blocks = [
            Block(p, None, n)
            for n, page in enumerate(reader.pages, 1)
            for p in _paragraphs(page.extract_text() or "")
        ]
    except PyPdfError as exc:
        raise ParseError("corrupt_file", "This PDF is damaged and cannot be read.") from exc
    if not blocks:
        raise ParseError("no_text", "No text found. Scanned PDFs are not supported.")
    return blocks


def _docx(data: bytes) -> list[Block]:
    from docx import Document
    from docx.table import Table

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_EXPANDED:
            raise ParseError("too_large", "The document is too large when unpacked.")
    try:
        document = Document(io.BytesIO(data))
    except Exception as exc:
        raise ParseError("corrupt_file", "This document is damaged and cannot be read.") from exc
    headings, blocks = _Headings(), list[Block]()
    for item in document.iter_inner_content():
        if isinstance(item, Table):
            rows = [[clean(c.text) for c in r.cells] for r in item.rows]
            for row in rows[1:]:
                text = "; ".join(f"{h}: {v}" for h, v in zip(rows[0], row, strict=False) if v)
                blocks.append(Block(text, headings.path))
            continue
        text, style = clean(item.text), (item.style.name if item.style else "") or ""
        if not text:
            continue
        if match := re.fullmatch(r"Heading (\d)", style):
            headings.push(int(match[1]), text)
        elif style == "Title":
            headings.push(0, text)
        else:
            blocks.append(Block(text, headings.path))
    return blocks


def _markdown(data: bytes) -> list[Block]:
    headings, blocks, buffer, fenced = _Headings(), list[Block](), list[str](), False

    def flush() -> None:
        blocks.extend(Block(p, headings.path) for p in _paragraphs("\n".join(buffer)))
        buffer.clear()

    text = re.sub(r"<!--.*?-->", "", _decode(data), flags=re.DOTALL)
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and (match := re.match(r"(#{1,6})\s+(.+?)\s*#*$", line)):
            flush()
            headings.push(len(match[1]), match[2])
        else:
            buffer.append(re.sub(r"\*\*|__|`", "", line))
    flush()
    return blocks


def _html(data: bytes) -> list[Block]:
    from bs4 import BeautifulSoup, Comment

    soup = BeautifulSoup(_decode(data), "html.parser")
    for tag in soup(["script", "style", "template", "noscript", "nav", "iframe", "svg", "form"]):
        tag.decompose()
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    # Text hidden from readers must not reach the model either.
    hidden = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0", re.I)
    for tag in soup.find_all(True):
        if not tag.decomposed and (
            tag.has_attr("hidden")
            or tag.get("aria-hidden") == "true"
            or hidden.search(str(tag.get("style", "")))
        ):
            tag.decompose()
    headings, blocks = _Headings(), list[Block]()
    containers = ["p", "li", "tr", "blockquote", "pre", "dd", "dt", "div", "section", "td"]
    for tag in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", *containers]):
        if re.fullmatch(r"h[1-6]", tag.name):
            headings.push(int(tag.name[1]), tag.get_text(" "))
        elif tag.name == "tr":
            cells = [clean(c.get_text(" ")) for c in tag.find_all(["td", "th"])]
            if text := " | ".join(c for c in cells if c):
                blocks.append(Block(text, headings.path))
        elif tag.name != "td" and not tag.find([*containers, "h1", "h2", "h3", "h4", "h5", "h6"]):
            if (text := clean(tag.get_text(" "))) and not tag.find_parent("tr"):
                blocks.append(Block(text, headings.path))
    return blocks


def _csv(data: bytes) -> list[Block]:
    text = _decode(data)
    try:
        dialect: type[csv.Dialect] | str = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = "excel"
    try:
        rows = [r for r in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
    except csv.Error as exc:
        raise ParseError("corrupt_file", "This CSV file cannot be read.") from exc
    if len(rows) > MAX_ROWS:
        raise ParseError("too_many_rows", f"The limit is {MAX_ROWS} rows.")
    if len(rows) < 2:
        raise ParseError("no_text", "The file needs a header row and at least one data row.")
    header = [clean(h) for h in rows[0]]
    lines = (
        "; ".join(f"{h}: {clean(v)}" for h, v in zip(header, r, strict=False) if v.strip())
        for r in rows[1:]
    )
    return [Block(line) for line in lines if line]


def parse(kind: str, data: bytes) -> list[Block]:
    if kind == "txt":
        blocks = [Block(p) for p in _paragraphs(_decode(data))]
    else:
        blocks = {"pdf": _pdf, "docx": _docx, "md": _markdown, "html": _html, "csv": _csv}[kind](
            data
        )
    if not blocks:
        raise ParseError("no_text", "No text was found in this file.")
    if sum(len(b.text) for b in blocks) > MAX_TEXT:
        raise ParseError("too_much_text", "The document has too much text. Split it into parts.")
    return blocks


async def parse_isolated(kind: str, data: bytes) -> list[Block]:
    """Parse in a child process, so that a hostile file can only harm that process."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.modules.knowledge.parsing",
        kind,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(process.communicate(data), PARSE_SECONDS)
    except TimeoutError as exc:
        process.kill()
        await process.wait()
        raise ParseError("timeout", "The file took too long to read.") from exc
    if process.returncode != 0:
        raise ParseError("parser_failed", "The file could not be read safely.")
    result = json.loads(out)
    if "error" in result:
        raise ParseError(*result["error"])
    return [Block(**b) for b in result["blocks"]]


def _child() -> None:
    if sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (PARSE_MEMORY, PARSE_MEMORY))
        resource.setrlimit(resource.RLIMIT_CPU, (PARSE_SECONDS, PARSE_SECONDS))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    result: dict[str, Any]
    try:
        result = {"blocks": [asdict(b) for b in parse(sys.argv[1], sys.stdin.buffer.read())]}
    except ParseError as exc:
        result = {"error": [exc.code, exc.detail]}
    sys.stdout.buffer.write(json.dumps(result).encode())


if __name__ == "__main__":
    _child()
