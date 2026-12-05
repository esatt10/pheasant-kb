"""The test PDF writer gives the same bytes on every run.

``pdf_write`` builds the PDFs the suite and the benchmark corpus read. PDFium
stamps each with the current second (``/CreationDate``) and a random file
``/ID``, so two fixtures built a second apart differed, and a harness test
that attached the same files twice saw two batches about once a run in three.
"""

from __future__ import annotations

import re
import time

import pypdfium2 as pdfium

from pheasant.ingestion import pdf_write
from pheasant.ingestion.pdf_write import text_pdf

LINES = [["Discount policy", "Orders with a discount above 15% need review."]]


def test_a_pdf_built_in_another_second_is_the_same_bytes():
    first = text_pdf(LINES)
    time.sleep(1.1)
    assert text_pdf(LINES) == first


def test_the_creation_date_is_fixed_without_moving_an_offset():
    stamped = text_pdf(LINES)
    assert b"/CreationDate(D:20000101000000" in stamped
    # Whatever second and zone PDFium wrote, the result is one set of bytes of
    # the same length, so the cross-reference table still points at objects.
    for written in (b"D:20261201092522+00'00'", b"D:19991231235959-05'00'"):
        raw = re.sub(rb"D:20000101000000\+00'00'", written, stamped)
        assert len(raw) == len(stamped)
        assert pdf_write._deterministic(raw) == stamped


def test_the_fixed_pdf_still_reads():
    document = pdfium.PdfDocument(text_pdf(LINES))
    try:
        text = document[0].get_textpage().get_text_range()
    finally:
        document.close()
    assert "discount above 15%" in text
