"""Retrieval unit tests: embeddings, fusion, planning (§6.4)."""
from __future__ import annotations

import numpy as np

from retrieval.embeddings import HashingEmbedder, cosine_topk
from retrieval.hybrid import HybridRetriever, plan_queries


class TestHashingEmbedder:
    async def test_deterministic(self):
        emb = HashingEmbedder(dim=128)
        v1 = (await emb.embed(["cross-scale attention mechanism"]))[0]
        v2 = (await emb.embed(["cross-scale attention mechanism"]))[0]
        assert np.allclose(v1, v2)

    async def test_lexical_similarity_ordering(self):
        emb = HashingEmbedder(dim=256)
        texts = [
            "跨尺度注意力机制用于生成模型",
            "cross-scale attention for generative models 跨尺度 注意力 生成",
            "completely unrelated cooking recipe with ingredients",
        ]
        vecs = await emb.embed(texts)
        sim_related = float(vecs[0] @ vecs[1])
        sim_unrelated = float(vecs[0] @ vecs[2])
        assert sim_related > sim_unrelated

    async def test_normalized(self):
        emb = HashingEmbedder(dim=64)
        v = (await emb.embed(["some text here"]))[0]
        assert abs(np.linalg.norm(v) - 1.0) < 1e-5

    async def test_empty(self):
        emb = HashingEmbedder(dim=64)
        assert (await emb.embed([])).shape == (0, 64)


class TestCosineTopK:
    def test_topk(self):
        q = np.array([1.0, 0.0])
        m = np.array([[1.0, 0.0], [0.0, 1.0], [0.9, 0.1]])
        hits = cosine_topk(q, m, 2)
        assert hits[0][0] == 0
        assert len(hits) == 2

    def test_empty_matrix(self):
        assert cosine_topk(np.array([1.0]), np.zeros((0, 1)), 5) == []


class TestRRF:
    def test_fusion_prefers_multi_channel_hits(self):
        import uuid

        a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        channels = {
            "fts": [("span", a, 0.9), ("span", b, 0.5)],
            "vector": [("span", b, 0.8), ("span", c, 0.7)],
        }
        fused = HybridRetriever._rrf(channels)
        # b appears in both channels -> should outrank single-channel a
        assert fused[0][1] == b
        kinds = {f[1] for f in fused}
        assert kinds == {a, b, c}

    def test_channel_scores_recorded(self):
        import uuid

        a = uuid.uuid4()
        fused = HybridRetriever._rrf({"fts": [("span", a, 0.9)],
                                      "vector": [("span", a, 0.8)]})
        assert set(fused[0][3].keys()) == {"fts", "vector"}


class TestQueryPlanning:
    def test_perspectives_expand(self):
        plans = plan_queries("跨尺度失配", perspectives=["mechanism", "counter"])
        assert len(plans) == 3
        assert any("机制" in p for p in plans)
        assert any("反例" in p or "失败" in p for p in plans)

    def test_base_query_first(self):
        assert plan_queries("abc")[0] == "abc"
