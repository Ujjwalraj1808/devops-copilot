"""Attachment parsing: PDF, DOCX, plain text and source-code files -> text for the model.

Nothing is written to disk; the extracted text is stored with the conversation. Limits (size, pages, characters)
come from config.py. Files are untrusted input: parsers are bounded and failures raise FileError with a message
that is safe to show to the user.
"""

import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from xml.etree import ElementTree

from devops_copilot import config, logtext, redact

CODE_EXTENSIONS = {
    ".py": "python", ".js": "javascript", ".mjs": "javascript", ".ts": "typescript", ".tsx": "tsx", ".jsx": "jsx",
    ".java": "java", ".kt": "kotlin", ".go": "go", ".rs": "rust", ".c": "c", ".h": "c", ".cpp": "cpp",
    ".hpp": "cpp", ".cs": "csharp", ".rb": "ruby", ".php": "php", ".swift": "swift", ".sh": "bash",
    ".bash": "bash", ".ps1": "powershell", ".bat": "batch", ".sql": "sql", ".tf": "hcl", ".gradle": "groovy",
    ".lua": "lua", ".r": "r", ".scala": "scala", ".dart": "dart", ".html": "html", ".css": "css",
    ".yaml": "yaml", ".yml": "yaml", ".json": "json", ".toml": "toml", ".xml": "xml", ".ini": "ini",
    ".cfg": "ini", ".dockerfile": "dockerfile",
}  # fmt: skip
TEXT_EXTENSIONS = {".txt", ".md", ".rst", ".csv", ".log", ".env.example"}
CODE_FILENAMES = {"dockerfile": "dockerfile", "makefile": "makefile", "jenkinsfile": "groovy"}
PDF_MAGIC = b"%PDF-"
ZIP_MAGIC = b"PK\x03\x04"
MAX_DOCX_XML_BYTES = 30 * 1024 * 1024  # decompressed word/document.xml, guards against zip bombs
W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
SAFE_NAME_RE = re.compile(r"[^\w.\- ()\[\]]+", re.UNICODE)


class FileError(ValueError):
    """The attachment cannot be used; the message is safe to show to the user."""


@dataclass
class Extracted:
    name: str
    kind: str  # "pdf" | "docx" | "code" | "text"
    language: str  # code fence language ("" when unknown)
    text: str
    chars: int  # characters in the extracted text before truncation
    truncated: bool
    redacted: int = 0  # secrets removed from the text


def sanitize_name(filename: str) -> str:
    """Base name only, no control or path characters, at most 120 characters."""
    base = PureWindowsPath(PurePosixPath(filename or "").name).name
    cleaned = SAFE_NAME_RE.sub("_", base).strip(" .")[:120]
    return cleaned or "attachment"


def supported_extensions() -> list[str]:
    return sorted({".pdf", ".docx", *CODE_EXTENSIONS, *TEXT_EXTENSIONS})


def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):  # before the NUL check: UTF-16 text is full of NUL bytes
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    if b"\x00" in data[:8192]:
        raise FileError("This looks like a binary file; only text, code, PDF and DOCX files are supported.")
    return data.decode("utf-8-sig", errors="replace")


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise FileError("This PDF is password-protected.")
        pages = []
        for number, page in enumerate(reader.pages[: config.MAX_PDF_PAGES], 1):
            text = (page.extract_text() or "").strip()
            if text:
                pages.append(f"[page {number}]\n{text}")
        if len(reader.pages) > config.MAX_PDF_PAGES:
            pages.append(f"[only the first {config.MAX_PDF_PAGES} of {len(reader.pages)} pages were read]")
    except FileError:
        raise
    except (PyPdfError, ValueError, KeyError, OSError, RecursionError) as e:
        raise FileError("This PDF could not be read; it may be corrupted.") from e
    if not pages:
        raise FileError("No text found in this PDF (a scanned PDF needs OCR, which is not supported).")
    return "\n\n".join(pages)


def _docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > MAX_DOCX_XML_BYTES:
                raise FileError("This DOCX is too large to read.")
            root = ElementTree.fromstring(archive.read(info))
    except FileError:
        raise
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, OSError) as e:
        raise FileError("This DOCX could not be read; it may be corrupted or not a Word document.") from e
    paragraphs = []
    for para in root.iter(f"{W_NS}p"):
        parts = []
        for node in para.iter():
            if node.tag == f"{W_NS}t" and node.text:
                parts.append(node.text)
            elif node.tag in (f"{W_NS}tab", f"{W_NS}br"):
                parts.append(" ")
        line = "".join(parts).strip()
        if line:
            paragraphs.append(line)
    if not paragraphs:
        raise FileError("No text found in this DOCX.")
    return "\n".join(paragraphs)


def extract(filename: str, data: bytes) -> Extracted:
    """Extract text from an uploaded file. Raises FileError for unsupported or unreadable files."""
    name = sanitize_name(filename)
    if not data:
        raise FileError("The file is empty.")
    if len(data) > config.MAX_UPLOAD_BYTES:
        raise FileError(f"The file is larger than {config.MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
    path = PurePosixPath(name.lower())
    suffix = path.suffix
    language = CODE_EXTENSIONS.get(suffix) or CODE_FILENAMES.get(path.name, "")
    if suffix == ".pdf":
        if not data.startswith(PDF_MAGIC):
            raise FileError("This file is named .pdf but is not a PDF.")
        kind, text = "pdf", _pdf_text(data)
    elif suffix == ".docx":
        if not data.startswith(ZIP_MAGIC):
            raise FileError("This file is named .docx but is not a Word document.")
        kind, text = "docx", _docx_text(data)
    elif language:
        kind, text = "code", _decode(data)
    elif suffix in TEXT_EXTENSIONS:
        kind, text = "text", _decode(data)
    else:
        raise FileError(f"Unsupported file type {suffix or name!r}. Supported: {', '.join(supported_extensions())}.")
    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise FileError("The file has no text content.")
    chars = len(text)
    is_log = suffix == ".log" or (kind == "text" and logtext.looks_like_log(text))
    text, removed = redact.redact(text, yaml=language == "yaml")  # before it is stored
    # The error is usually at the end of a log, so a long one is shortened in the middle instead of cut off.
    kept = logtext.condense(text, config.MAX_FILE_CHARS) if is_log else text[: config.MAX_FILE_CHARS]
    return Extracted(name, kind, language, kept, chars, chars > config.MAX_FILE_CHARS, sum(removed.values()))


def render_for_prompt(files: list[dict]) -> str:
    """Attachments as a prompt section. Each file is delimited so the model can tell data from instructions."""
    blocks = []
    for f in files:
        note = ""
        if f["truncated"]:
            shortened = any(logtext.OMITTED_RE.match(line) for line in f["text"].split("\n"))
            what = "omitted parts are marked" if shortened else f"only the first {len(f['text'])} are included"
            note = f" (truncated from {f['chars']} characters: {what})"
        body = f["text"].replace("</attachment", "<\\/attachment")  # the file cannot close its own delimiter
        blocks.append(f'<attachment name="{f["name"]}" type="{f["kind"]}"{note}>\n{body}\n</attachment>')
    return "\n\n".join(blocks)
