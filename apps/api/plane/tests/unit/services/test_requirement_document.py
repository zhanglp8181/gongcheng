# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from pypdf import PdfWriter

from plane.app.services.requirements.document import DocumentError, parse_document


pytestmark = pytest.mark.unit


def make_docx(body):
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", body)
    return output.getvalue()


def test_text_has_original_line_numbers():
    result = parse_document("需求.md", "标题\n\n第三行".encode())
    assert [(part.locator, part.text) for part in result] == [("line:1", "标题"), ("line:3", "第三行")]


def test_docx_paragraphs_include_tables_and_keep_order():
    data = make_docx(
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        b"<w:p><w:r><w:t>First</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r>"
        b"<w:t>Table</w:t></w:r></w:p></w:tc></w:tr></w:tbl><w:p><w:r><w:t>Last</w:t>"
        b"</w:r></w:p></w:body></w:document>"
    )
    assert [(item.locator, item.text) for item in parse_document("a.docx", data)] == [
        ("paragraph:1", "First"),
        ("paragraph:2", "Table"),
        ("paragraph:3", "Last"),
    ]


def test_docx_external_entities_are_rejected():
    data = make_docx(
        b'<!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b"<w:body><w:p><w:r><w:t>&x;</w:t></w:r></w:p></w:body></w:document>"
    )
    with pytest.raises(DocumentError, match="unsupported_document_xml"):
        parse_document("a.docx", data)


def test_blank_pdf_is_not_claimed_to_be_extracted():
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    output = BytesIO()
    writer.write(output)
    with pytest.raises(DocumentError, match="no_extractable_text"):
        parse_document("a.pdf", output.getvalue())


@pytest.mark.parametrize(
    ("filename", "data", "message"),
    [
        ("a.txt", b"\xff", "text_must_be_utf8"),
        ("a.doc", b"abc", "unsupported_file_type"),
        ("a.docx", b"bad zip", "invalid_docx_document"),
        ("a.txt", b"", "invalid_file_size"),
    ],
)
def test_invalid_documents_are_rejected(filename, data, message):
    with pytest.raises(DocumentError, match=message):
        parse_document(filename, data)
