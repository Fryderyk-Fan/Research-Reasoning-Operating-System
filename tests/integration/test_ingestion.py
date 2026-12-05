"""Ingestion integration tests with the real arXiv PDF (AC-01, FR-003/004/005)."""
from __future__ import annotations

import pytest
from domain.errors import ValidationFailedError


class TestPdfIngestion:
    async def test_full_pipeline_real_pdf(self, svc, sample_pdf_bytes):
        job = await svc.import_pdf(
            sample_pdf_bytes, "attention.pdf",
            {"title": "Attention Is All You Need", "authors": ["Vaswani et al."],
             "year": 2017, "arxiv_id": "1706.03762"})
        assert job["status"] == "completed"
        assert job["document_id"] and job["paper_id"]

        detail = await svc.get_job(job["job_id"])
        stages = {h["stage"] for h in detail["stage_history"]}
        assert {"dedup", "parse", "extract", "index"} <= stages

        # spans locatable with page + offsets + quality (AC-01)
        spans = await svc.document_spans(job["document_id"], q="attention")
        assert len(spans) > 5
        assert all("page" in s and "parse_quality" in s for s in spans)

        # extraction card: every contribution carries span citations (§6.3)
        paper = await svc.paper_detail(job["paper_id"])
        assert paper["full_text_available"] is True
        extraction = paper["extraction"]
        assert extraction["contributions"], "应抽取出至少一条贡献"
        for contrib in extraction["contributions"]:
            assert contrib["span_ids"], "贡献必须带 span 引用"
        assert extraction["extraction_status"] == "pending_review"

    async def test_duplicate_import_deduped(self, svc, sample_pdf_bytes):
        j1 = await svc.import_pdf(sample_pdf_bytes, "paper.pdf")
        j2 = await svc.import_pdf(sample_pdf_bytes, "paper-copy.pdf")
        assert j2["document_id"] == j1["document_id"]  # content-hash dedup

    async def test_invalid_pdf_rejected(self, svc):
        with pytest.raises(ValidationFailedError):
            await svc.import_pdf(b"definitely not a pdf", "fake.pdf")

    async def test_search_locates_real_content(self, svc, sample_pdf_bytes):
        job = await svc.import_pdf(sample_pdf_bytes, "attention.pdf")
        assert job["status"] == "completed"
        bundle = await svc.search_evidence(
            "multi-head attention 机制 scaled dot-product",
            scope={"local": True, "external": False, "experiments": False})
        assert bundle["supporting"], "应检索到支持证据"
        top = bundle["supporting"][0]
        assert top["source"]["page"] >= 1
        assert top["source"]["span_id"]
        assert any("外部" in n for n in bundle["retrieval_notes"])

    async def test_no_hits_is_honest(self, svc):
        bundle = await svc.search_evidence(
            "quantum chromodynamics lattice gauge",
            scope={"local": True, "external": False, "experiments": False})
        assert bundle["supporting"] == []
        assert "local_index_no_hits" in bundle["coverage"]["failed_sources"]
        assert any("不能据此断言" in n for n in bundle["retrieval_notes"])
