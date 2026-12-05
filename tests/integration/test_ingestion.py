"""Ingestion integration tests with the real arXiv PDF (AC-01, FR-003/004/005)."""
from __future__ import annotations


class TestPdfIngestion:
    async def test_full_pipeline_real_pdf(self, client, auth_headers, sample_pdf_bytes):
        # import the real paper through the API (multipart upload)
        resp = await client.post(
            "/api/v1/documents/import",
            files={"file": ("attention.pdf", sample_pdf_bytes, "application/pdf")},
            data={"metadata_json": '{"title": "Attention Is All You Need",'
                                   ' "authors": ["Vaswani et al."], "year": 2017,'
                                   ' "arxiv_id": "1706.03762"}'},
            headers=auth_headers,
        )
        assert resp.status_code == 202, resp.text
        job = resp.json()
        assert job["status"] == "completed"
        assert job["document_id"] and job["paper_id"]

        # job detail exposes stage history (§6.2)
        resp = await client.get(f"/api/v1/jobs/{job['job_id']}", headers=auth_headers)
        detail = resp.json()
        stages = {h["stage"] for h in detail["stage_history"]}
        assert {"dedup", "parse", "extract", "index"} <= stages

        # spans are locatable with page + offsets + quality (AC-01)
        resp = await client.get(
            f"/api/v1/documents/{job['document_id']}/spans?q=attention",
            headers=auth_headers)
        spans = resp.json()
        assert len(spans) > 5
        assert all("page" in s and "parse_quality" in s for s in spans)

        # paper card holds span-cited extraction (§6.3)
        resp = await client.get(f"/api/v1/papers/{job['paper_id']}",
                                headers=auth_headers)
        paper = resp.json()
        assert paper["full_text_available"] is True
        extraction = paper["extraction"]
        assert extraction["contributions"], "应抽取出至少一条贡献"
        for contrib in extraction["contributions"]:
            assert contrib["span_ids"], "贡献必须带 span 引用"
        assert extraction["extraction_status"] == "pending_review"

    async def test_duplicate_import_deduped(self, client, auth_headers, sample_pdf_bytes):
        files = {"file": ("paper.pdf", sample_pdf_bytes, "application/pdf")}
        resp1 = await client.post("/api/v1/documents/import", files=files,
                                  headers=auth_headers)
        doc1 = resp1.json()["document_id"]
        resp2 = await client.post("/api/v1/documents/import",
                                  files={"file": ("paper-copy.pdf", sample_pdf_bytes,
                                                  "application/pdf")},
                                  headers=auth_headers)
        body = resp2.json()
        assert body["document_id"] == doc1  # content-hash dedup (§6.3)

    async def test_invalid_pdf_rejected(self, client, auth_headers):
        resp = await client.post(
            "/api/v1/documents/import",
            files={"file": ("fake.pdf", b"definitely not a pdf", "application/pdf")},
            headers=auth_headers)
        assert resp.status_code == 422

    async def test_search_locates_real_content(self, client, auth_headers,
                                               sample_pdf_bytes):
        resp = await client.post(
            "/api/v1/documents/import",
            files={"file": ("attention.pdf", sample_pdf_bytes, "application/pdf")},
            headers=auth_headers)
        assert resp.json()["status"] == "completed"

        resp = await client.post("/api/v1/evidence/search", json={
            "query": "multi-head attention 机制 scaled dot-product",
            "scope": {"local": True, "external": False, "experiments": False},
        }, headers=auth_headers)
        bundle = resp.json()
        assert bundle["supporting"], "应检索到支持证据"
        top = bundle["supporting"][0]
        assert top["source"]["page"] >= 1
        assert top["source"]["span_id"]
        # retrieval notes must declare external sources were not used (§6.4)
        assert any("外部" in n for n in bundle["retrieval_notes"])

    async def test_no_hits_is_honest(self, client, auth_headers):
        resp = await client.post("/api/v1/evidence/search", json={
            "query": "quantum chromodynamics lattice gauge",
            "scope": {"local": True, "external": False, "experiments": False},
        }, headers=auth_headers)
        bundle = resp.json()
        assert bundle["supporting"] == []
        assert "local_index_no_hits" in bundle["coverage"]["failed_sources"]
        assert any("不能据此断言" in n for n in bundle["retrieval_notes"])
