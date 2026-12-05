"""PDF parser unit tests with the real arXiv fixture (FR-004, AC-01 basis)."""
from __future__ import annotations

import pytest

from ingestion.parsers.pdf import PypdfParser


@pytest.fixture(scope="module")
def parsed(sample_pdf_bytes_module):
    return PypdfParser().parse(sample_pdf_bytes_module)


@pytest.fixture(scope="module")
def sample_pdf_bytes_module():
    from pathlib import Path

    pdf = Path(__file__).resolve().parents[2] / "evals" / "fixtures" / \
        "attention_is_all_you_need.pdf"
    if not pdf.exists():
        pytest.skip("示例 PDF 不存在")
    return pdf.read_bytes()


class TestRealPdfParsing:
    def test_page_count(self, parsed):
        assert parsed.page_count >= 10

    def test_spans_have_pages_and_offsets(self, parsed):
        assert len(parsed.spans) > 50
        for span in parsed.spans[:50]:
            assert span.page >= 1
            assert span.end_offset >= span.start_offset
            assert span.text

    def test_sections_detected(self, parsed):
        sections = {s.section.lower() for s in parsed.spans if s.section}
        assert any("introduction" in s for s in sections)
        assert any("attention" in s or "method" in s or "model" in s for s in sections)

    def test_references_detected(self, parsed):
        refs = [s for s in parsed.spans if s.span_kind == "reference"]
        assert len(refs) >= 10  # the transformer paper has ~40 references

    def test_formula_quality_marked_low(self, parsed):
        # formulas from PDF text layers are unreliable -> parse_quality=low (§6.2)
        formulas = [s for s in parsed.spans if s.span_kind == "formula"]
        if formulas:
            assert all(f.parse_quality == "low" for f in formulas)

    def test_overall_quality_not_failed(self, parsed):
        assert parsed.parse_quality in ("high", "medium")
        assert parsed.parser_name == "pypdf"

    def test_content_actually_from_paper(self, parsed):
        text = " ".join(s.text for s in parsed.spans[:200]).lower()
        assert "attention" in text
        assert "transformer" in text or "sequence" in text

    def test_invalid_pdf_fails_honestly(self):
        result = PypdfParser().parse(b"not a pdf at all")
        assert result.parse_quality == "failed"
        assert result.warnings
