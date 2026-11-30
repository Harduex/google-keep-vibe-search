import re
from typing import Iterable

from app.domain.model import Document, content_hash

FRONTMATTER_RE = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)
CODEBLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
URL_RE = re.compile(r"https?://\S+")
MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
MD_SYNTAX_RE = re.compile(r"[#*_>`~]+")
WHITESPACE_RE = re.compile(r"\s+")


def clean_note(text: str) -> str:
    text = FRONTMATTER_RE.sub("", text)
    text = CODEBLOCK_RE.sub(" ", text)
    text = MD_LINK_RE.sub(r"\1", text)
    text = URL_RE.sub(" ", text)
    text = MD_SYNTAX_RE.sub(" ", text)
    text = WHITESPACE_RE.sub(" ", text)
    return text.strip()


def strip_type_prefixes(title: str, type_prefixes: Iterable[str] = ()) -> str:
    """Strip configured leading note-type prefixes (e.g. 'Tip: ') from ``title``."""
    out = title or ""
    for prefix in type_prefixes:
        if prefix:
            pattern = r"^\s*" + re.escape(prefix) + r"\s*[:\-—]\s+"
            out = re.sub(pattern, "", out, flags=re.IGNORECASE)
    return out


def prepare_note_text(title: str, body: str, type_prefixes: Iterable[str] = ()) -> str:
    """Canonical note text preparation shared between ingest and search."""
    stripped_title = strip_type_prefixes(title or "", type_prefixes)
    return clean_note(f"{stripped_title} {body or ''}".strip())


def note_vector_digest(doc: Document, type_prefixes: Iterable[str] = ()) -> str:
    """Return the canonical embedding input digest for ``doc``.

    Reuses ``doc.content_hash`` whenever prefix stripping does not alter the title,
    so ingest and search share the exact same key with zero redundant encodes.
    """
    raw_title = doc.title or ""
    stripped_title = strip_type_prefixes(raw_title, type_prefixes)
    if stripped_title == raw_title and doc.content_hash:
        return doc.content_hash
    return content_hash(stripped_title, doc.body or "")
