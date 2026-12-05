"""Contract tests: external service adapters against recorded responses.

These tests verify our client code speaks the correct protocol shapes. They do
NOT claim live external verification — that requires real credentials and is
tracked in docs/requirements-traceability.md as pending external validation.
"""
from __future__ import annotations

import json

import httpx
import pytest

from domain.errors import SourceUnavailableError
from ingestion.sources.external import (
    ArxivResolver,
    DoiResolver,
    OpenAlexClient,
    ZoteroClient,
)

# ----------------------------------------------------------- recorded fixtures
CSL_JSON = {
    "title": "Attention Is All You Need",
    "author": [{"given": "Ashish", "family": "Vaswani"},
               {"given": "Noam", "family": "Shazeer"}],
    "issued": {"date-parts": [[2017]]},
    "container-title": "Advances in Neural Information Processing Systems",
    "abstract": "The dominant sequence transduction models...",
    "DOI": "10.48550/arXiv.1706.03762",
}

ARXIV_ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/1706.03762v5</id>
    <published>2017-06-12T17:57:34Z</published>
    <title>Attention Is All You Need</title>
    <summary>The dominant sequence transduction models are based on complex
    recurrent or convolutional neural networks.</summary>
    <author><name>Ashish Vaswani</name></author>
    <author><name>Noam Shazeer</name></author>
    <arxiv:doi>10.48550/arXiv.1706.03762</arxiv:doi>
  </entry>
</feed>
"""

OPENALEX_WORKS = {
    "results": [{
        "id": "https://openalex.org/W2626778328",
        "display_name": "Attention Is All You Need",
        "publication_year": 2017,
        "doi": "https://doi.org/10.48550/arXiv.1706.03762",
        "authorships": [{"author": {"display_name": "Ashish Vaswani"}}],
        "primary_location": {"source": {"display_name": "NeurIPS"}},
        "abstract_inverted_index": {"The": [0], "dominant": [1], "sequence": [2]},
    }]
}

ZOTERO_ITEMS = [{
    "key": "ABCD1234",
    "version": 42,
    "data": {
        "itemType": "journalArticle",
        "title": "Attention Is All You Need",
        "creators": [{"firstName": "Ashish", "lastName": "Vaswani"}],
        "date": "2017",
        "DOI": "10.48550/arXiv.1706.03762",
        "abstractNote": "The dominant sequence transduction models...",
        "publicationTitle": "NeurIPS",
        "tags": [{"tag": "transformers"}],
    },
}]


def _mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class TestDoiResolver:
    async def test_csl_json_parsing(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert "doi.org" in str(request.url)
            assert request.headers["Accept"] == "application/vnd.citationstyles.csl+json"
            return httpx.Response(200, json=CSL_JSON)

        resolver = DoiResolver(client=_mock_client(handler))
        meta = await resolver.resolve("10.48550/arXiv.1706.03762")
        assert meta.title == "Attention Is All You Need"
        assert meta.authors == ["Ashish Vaswani", "Noam Shazeer"]
        assert meta.year == 2017
        assert meta.doi == "10.48550/arXiv.1706.03762"

    async def test_http_error_is_source_unavailable(self):
        def handler(request):
            return httpx.Response(404, text="not found")

        resolver = DoiResolver(client=_mock_client(handler))
        with pytest.raises(SourceUnavailableError):
            await resolver.resolve("10.0000/nonexistent")


class TestArxivResolver:
    async def test_atom_parsing(self):
        def handler(request):
            assert "export.arxiv.org" in str(request.url)
            return httpx.Response(200, text=ARXIV_ATOM)

        resolver = ArxivResolver(client=_mock_client(handler))
        meta = await resolver.resolve("1706.03762")
        assert meta.title == "Attention Is All You Need"
        assert meta.year == 2017
        assert "Ashish Vaswani" in meta.authors
        assert meta.doi == "10.48550/arXiv.1706.03762"


class TestOpenAlex:
    async def test_works_search(self):
        def handler(request):
            assert "api.openalex.org/works" in str(request.url)
            return httpx.Response(200, json=OPENALEX_WORKS)

        client = OpenAlexClient(client=_mock_client(handler), contact_email="t@t.com")
        results = await client.search_works("attention")
        assert len(results) == 1
        assert results[0].title == "Attention Is All You Need"
        assert results[0].doi == "10.48550/arXiv.1706.03762"
        assert results[0].abstract == "The dominant sequence"
        assert results[0].venue == "NeurIPS"


class TestZotero:
    def test_missing_credentials_refused(self, monkeypatch):
        monkeypatch.delenv("ZOTERO_API_KEY", raising=False)
        monkeypatch.delenv("ZOTERO_LIBRARY_ID", raising=False)
        with pytest.raises(SourceUnavailableError) as exc_info:
            ZoteroClient(api_key="", library_id="")
        assert "ZOTERO" in str(exc_info.value)

    async def test_items_parsing(self):
        def handler(request):
            assert request.headers["Zotero-API-Key"] == "test-key"
            assert request.headers["Zotero-API-Version"] == "3"
            assert "/users/12345/items" in str(request.url)
            return httpx.Response(200, json=ZOTERO_ITEMS)

        client = ZoteroClient(api_key="test-key", library_id="12345",
                              client=_mock_client(handler))
        items = await client.list_items()
        assert len(items) == 1
        meta = ZoteroClient.to_metadata(items[0])
        assert meta.title == "Attention Is All You Need"
        assert meta.doi == "10.48550/arXiv.1706.03762"
        assert meta.raw["key"] == "ABCD1234"

    async def test_forbidden_is_source_unavailable(self):
        def handler(request):
            return httpx.Response(403, text="forbidden")

        client = ZoteroClient(api_key="bad", library_id="1",
                              client=_mock_client(handler))
        with pytest.raises(SourceUnavailableError):
            await client.list_items()


class TestOpenAIProvider:
    """Model gateway against a recorded OpenAI-compatible endpoint."""

    async def test_structured_invocation(self):
        from model_gateway.gateway import ChatMessage, OpenAICompatibleProvider

        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["auth"] = request.headers.get("Authorization")
            body = json.loads(request.content)
            captured["response_format"] = body.get("response_format")
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps({
                    "task_id": "t1", "role": "orchestrator", "status": "completed",
                    "summary": "ok", "findings": [], "counterarguments": [],
                    "unknowns": [], "recommendation": "", "proposed_next_actions": [],
                    "human_review_recommended": False, "output_schema_version": "1.0",
                })}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            })

        from domain.schemas.agent_io import AgentResult

        provider = OpenAICompatibleProvider(
            api_base_url="https://llm.example.com/v1", api_key="sk-test",
            model="test-model", client=_mock_client(handler),
        )
        result = await provider.invoke_structured(
            system="sys", messages=[ChatMessage(role="user", content="hi")],
            output_model=AgentResult,
        )
        assert captured["url"] == "https://llm.example.com/v1/chat/completions"
        assert captured["auth"] == "Bearer sk-test"
        assert captured["response_format"]["type"] == "json_schema"
        assert result.data["summary"] == "ok"
        assert result.usage.prompt_tokens == 10

    async def test_provider_error_raises_model_provider_error(self):
        from domain.errors import ModelProviderError
        from domain.schemas.agent_io import AgentResult
        from model_gateway.gateway import ChatMessage, OpenAICompatibleProvider

        def handler(request):
            return httpx.Response(500, text="internal error")

        provider = OpenAICompatibleProvider(
            api_base_url="https://llm.example.com/v1", api_key="k",
            model="m", client=_mock_client(handler),
        )
        with pytest.raises(ModelProviderError):
            await provider.invoke_structured(
                system="s", messages=[ChatMessage(role="user", content="x")],
                output_model=AgentResult,
            )

    async def test_json_repair_pass(self):
        from domain.schemas.agent_io import AgentResult
        from model_gateway.gateway import ChatMessage, OpenAICompatibleProvider

        calls = []

        def handler(request):
            calls.append(1)
            if len(calls) == 1:
                content = "这不是JSON"
            else:
                content = json.dumps({
                    "task_id": "t", "role": "r", "status": "completed",
                    "summary": "repaired", "findings": [], "counterarguments": [],
                    "unknowns": [], "recommendation": "", "proposed_next_actions": [],
                    "human_review_recommended": False, "output_schema_version": "1.0",
                })
            return httpx.Response(200, json={
                "choices": [{"message": {"content": content}}], "usage": {}})

        provider = OpenAICompatibleProvider(
            api_base_url="https://x.example.com/v1", api_key="k", model="m",
            client=_mock_client(handler),
        )
        result = await provider.invoke_structured(
            system="s", messages=[ChatMessage(role="user", content="x")],
            output_model=AgentResult,
        )
        assert result.repaired is True
        assert result.data["summary"] == "repaired"
        assert len(calls) == 2


class TestQdrantAdapter:
    async def test_search_request_shape(self):
        import uuid as uuid_mod

        from retrieval.embeddings import HashingEmbedder
        from retrieval.indexers import QdrantVectorIndex

        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["body"] = json.loads(request.content)
            return httpx.Response(200, json={"result": [{
                "id": "pt1", "score": 0.87,
                "payload": {"owner_kind": "span",
                            "owner_id": str(uuid_mod.uuid4()),
                            "workspace_id": "w1"},
            }]})

        index = QdrantVectorIndex(HashingEmbedder(dim=64),
                                  base_url="http://qdrant.test:6333")
        # patch httpx.AsyncClient used inside the adapter
        import retrieval.indexers as idx_mod

        original = httpx.AsyncClient

        class PatchedClient(httpx.AsyncClient):
            def __init__(self, *args, **kwargs):
                kwargs["transport"] = httpx.MockTransport(handler)
                super().__init__(*args, **kwargs)

        idx_mod.httpx.AsyncClient = PatchedClient
        try:
            ws = uuid_mod.uuid4()
            hits = await index.search(None, workspace_id=ws, query="attention",
                                      owner_kinds=["span"], limit=5)
        finally:
            idx_mod.httpx.AsyncClient = original
        assert "points/search" in captured["url"]
        assert captured["body"]["filter"]["must"][0]["key"] == "workspace_id"
        assert len(hits) == 1 and hits[0][0] == "span" and hits[0][2] == 0.87

    def test_missing_url_refused(self, monkeypatch):
        from retrieval.embeddings import HashingEmbedder
        from retrieval.indexers import QdrantVectorIndex

        monkeypatch.delenv("QDRANT_URL", raising=False)
        with pytest.raises(SourceUnavailableError):
            QdrantVectorIndex(HashingEmbedder(), base_url="")
