# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Extract requirement text with verifiable locations, without inventing page numbers."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePath
from zipfile import BadZipFile, ZipFile

from lxml import etree
from pypdf import PdfReader
from pypdf.errors import PdfReadError


MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_DOCUMENT_XML_BYTES = 20 * 1024 * 1024
MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 3000
MAX_PAGES = 200
MAX_FRAGMENTS = 10000
MAX_TEXT_CHARS = 2_000_000
MAX_FRAGMENT_CHARS = 100_000
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


class DocumentError(ValueError):
    """A document cannot be safely read or does not contain extractable text."""


@dataclass(frozen=True)
class Fragment:
    locator: str
    text: str


def _check_fragments(fragments):
    if not fragments:
        raise DocumentError("no_extractable_text")
    if len(fragments) > MAX_FRAGMENTS:
        raise DocumentError("too_many_fragments")
    if any(len(item.text) > MAX_FRAGMENT_CHARS for item in fragments):
        raise DocumentError("fragment_too_long")
    if sum(len(item.text) for item in fragments) > MAX_TEXT_CHARS:
        raise DocumentError("extracted_text_too_long")
    return fragments


def _parse_text(data):
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DocumentError("text_must_be_utf8") from exc
    if "\x00" in content:
        raise DocumentError("invalid_text")
    return [
        Fragment(f"line:{index}", line.strip()) for index, line in enumerate(content.splitlines(), 1) if line.strip()
    ]


def _parse_docx(data):
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ARCHIVE_ENTRIES or sum(entry.file_size for entry in entries) > MAX_ARCHIVE_BYTES:
                raise DocumentError("document_archive_too_large")
            matches = [entry for entry in entries if entry.filename == "word/document.xml"]
            if len(matches) != 1 or matches[0].file_size > MAX_DOCUMENT_XML_BYTES:
                raise DocumentError("invalid_docx_document")
            if matches[0].flag_bits & 1:
                raise DocumentError("encrypted_document")
            xml = archive.read(matches[0])
    except (BadZipFile, KeyError, RuntimeError, OSError) as exc:
        raise DocumentError("invalid_docx_document") from exc

    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
        root = etree.fromstring(xml, parser=parser)
        if root.getroottree().docinfo.doctype:
            raise DocumentError("unsupported_document_xml")
        paragraphs = root.xpath("./w:body//w:p", namespaces={"w": WORD_NS})
        fragments = []
        for index, paragraph in enumerate(paragraphs, 1):
            parts = []
            for node in paragraph.iter():
                if node.tag == f"{{{WORD_NS}}}t":
                    parts.append(node.text or "")
                elif node.tag == f"{{{WORD_NS}}}tab":
                    parts.append("\t")
                elif node.tag in (f"{{{WORD_NS}}}br", f"{{{WORD_NS}}}cr"):
                    parts.append("\n")
            text = "".join(parts).strip()
            if text:
                fragments.append(Fragment(f"paragraph:{index}", text))
        return fragments
    except (etree.XMLSyntaxError, ValueError) as exc:
        if isinstance(exc, DocumentError):
            raise
        raise DocumentError("invalid_docx_document") from exc


def _parse_pdf(data):
    try:
        reader = PdfReader(BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise DocumentError("encrypted_document")
        if len(reader.pages) > MAX_PAGES:
            raise DocumentError("too_many_pages")
        fragments = []
        for index, page in enumerate(reader.pages, 1):
            text = (page.extract_text() or "").strip()
            if text:
                fragments.append(Fragment(f"page:{index}", text))
        return fragments
    except (PdfReadError, ValueError, OSError, RecursionError) as exc:
        if isinstance(exc, DocumentError):
            raise
        raise DocumentError("invalid_pdf_document") from exc


def parse_document(filename, data):
    """Return ordered fragments; caller runs parsing in a resource-limited worker."""
    if not isinstance(data, bytes) or not data or len(data) > MAX_FILE_BYTES:
        raise DocumentError("invalid_file_size")
    suffix = PurePath(filename).suffix.lower()
    if suffix in (".txt", ".md"):
        fragments = _parse_text(data)
    elif suffix == ".docx":
        fragments = _parse_docx(data)
    elif suffix == ".pdf":
        fragments = _parse_pdf(data)
    else:
        raise DocumentError("unsupported_file_type")
    return _check_fragments(fragments)
