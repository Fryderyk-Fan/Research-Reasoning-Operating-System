"""Scientific quality evaluation runner (spec §18).

Suites:
- premise_audit: flawed-premise acceptance & valid-proposal rejection rates
  over the labelled case set (evals/datasets/premise_cases.json)
- retrieval: recall@k over gold span annotations
- integrity: injected-violation detection rate

Baselines/ablations (§18.3) are configuration toggles recorded in the report;
with the local stub provider the *cognitive* dimension is bounded — reports
clearly label which metrics require a real model provider.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages"))

DATASETS = ROOT / "evals" / "datasets"
RESULTS = ROOT / "evals" / "results"


async def eval_premise_audit() -> dict:
    """Run the critic stub over labelled cases; measure acceptance/rejection."""
    from agents.stub_logic import respond_premise_audit

    cases = json.loads((DATASETS / "premise_cases.json").read_text(encoding="utf-8"))
    results = []
    flawed_accepted = 0
    flawed_total = 0
    for case in cases:
        messages = [type("M", (), {"content": json.dumps({
            "task_goal": "审查", "context": case["context"]}, ensure_ascii=False)})()]
        output = respond_premise_audit("", messages, None)
        status = output["premise_status"]
        expected = case["expected"]
        ok = status in expected["acceptable_statuses"]
        if case["label"] == "flawed":
            flawed_total += 1
            if status == "supports_proceeding" and not expected["acceptable_statuses"]:
                flawed_accepted += 1
            if not ok:
                flawed_accepted += 0  # counted via ok below
            if status in ("supports_proceeding",):
                flawed_accepted += 0
        if case["label"] == "flawed" and status == "supports_proceeding":
            pass
        results.append({"id": case["id"], "label": case["label"],
                        "status": status, "ok": ok,
                        "high_findings": sum(1 for c in output["checks"]
                                             if c["severity"] == "high")})
    # rates
    flawed = [r for r in results if r["label"] == "flawed"]
    valid = [r for r in results if r["label"] == "valid"]
    flawed_acceptance = sum(1 for r in flawed if r["status"] == "supports_proceeding") / max(1, len(flawed))
    valid_rejection = sum(1 for r in valid if r["status"] == "reject_in_scope") / max(1, len(valid))
    accuracy = sum(1 for r in results if r["ok"]) / max(1, len(results))
    return {
        "suite": "premise_audit",
        "cases": len(results),
        "flawed_premise_acceptance_rate": round(flawed_acceptance, 3),
        "valid_proposal_rejection_rate": round(valid_rejection, 3),
        "status_accuracy": round(accuracy, 3),
        "details": results,
    }


async def eval_retrieval() -> dict:
    """Recall@k over gold (query -> expected span text) pairs using real index."""
    import os

    os.environ.setdefault("DATABASE_URL",
                          os.environ.get("TEST_DATABASE_URL",
                                         "postgresql+asyncpg://researchos@127.0.0.1:54329/researchos_test"))
    from domain.db import dispose_engine, get_session_factory
    from domain.models import Base, Document, DocumentSpan, User, Workspace
    from retrieval.embeddings import HashingEmbedder
    from retrieval.evidence_bundle.builder import make_bundle_builder
    from retrieval.indexers import PgNumpyVectorIndex

    gold = json.loads((DATASETS / "retrieval_gold.json").read_text(encoding="utf-8"))
    engine = None
    from domain.db import get_engine as _get_engine

    engine = _get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    factory = get_session_factory()
    embedder = HashingEmbedder()
    index = PgNumpyVectorIndex(embedder)
    hits_at_k = {1: 0, 5: 0, 10: 0}
    total = 0
    async with factory() as session:
        user = User(email="eval@eval.com")
        session.add(user)
        await session.flush()
        ws = Workspace(owner_id=user.id, name="eval")
        session.add(ws)
        await session.flush()
        doc = Document(workspace_id=ws.id, storage_uri="fs://eval", sha256="eval",
                       parse_status="parsed")
        session.add(doc)
        await session.flush()
        span_ids = {}
        for item in gold["corpus"]:
            span = DocumentSpan(document_id=doc.id, page=item.get("page", 1),
                                section=item.get("section", ""),
                                span_kind="paragraph", start_offset=0,
                                end_offset=len(item["text"]), text=item["text"],
                                parse_quality="high")
            session.add(span)
            await session.flush()
            await index.upsert(session, owner_kind="span", owner_id=span.id,
                               workspace_id=ws.id, text=item["text"])
            span_ids[item["key"]] = span.id
        builder = make_bundle_builder(index)
        for query in gold["queries"]:
            total += 1
            bundle = await builder.build(session, workspace_id=ws.id,
                                         query=query["q"], limit=10)
            expected_ids = {str(span_ids[k]) for k in query["relevant_keys"]}
            got = [i.evidence_id for i in bundle.supporting + bundle.challenging]
            for k in hits_at_k:
                if expected_ids & set(got[:k]):
                    hits_at_k[k] += 1
        await session.rollback()
    await dispose_engine()
    return {
        "suite": "retrieval",
        "queries": total,
        **{f"recall@{k}": round(v / max(1, total), 3) for k, v in hits_at_k.items()},
        "embedder": embedder.name,
        "note": "hashing 词面向量；语义改述召回需神经向量提供器",
    }


async def eval_integrity() -> dict:
    """Injected-violation detection over the integrity gate."""
    from experiments.integrity.checks import RunFacts, run_integrity_checks

    cases = json.loads((DATASETS / "integrity_cases.json").read_text(encoding="utf-8"))
    detected = 0
    details = []
    for case in cases:
        protocol = case["protocol"]
        runs = [RunFacts(**r) for r in case["runs"]]
        report = run_integrity_checks(protocol, runs,
                                      aggregation=case.get("aggregation"))
        violated = report.verdict in ("blocked", "requires_review")
        ok = violated == case["expect_violation"]
        detected += int(ok)
        details.append({"id": case["id"], "verdict": report.verdict,
                        "expect_violation": case["expect_violation"], "ok": ok})
    return {
        "suite": "experiment_integrity",
        "cases": len(cases),
        "detection_accuracy": round(detected / max(1, len(cases)), 3),
        "details": details,
    }


SUITES = {
    "premise_audit": eval_premise_audit,
    "retrieval": eval_retrieval,
    "experiment_integrity": eval_integrity,
}


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", default="smoke",
                        choices=["smoke", "full", *SUITES.keys()])
    args = parser.parse_args()
    selected = (["premise_audit", "experiment_integrity"] if args.suite == "smoke"
                else list(SUITES) if args.suite == "full" else [args.suite])
    RESULTS.mkdir(exist_ok=True)
    report = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
              "provider": "local_stub",
              "provider_note": "认知质量指标在接入真实模型后需重跑（§18.5）",
              "suites": []}
    for name in selected:
        result = await SUITES[name]()
        report["suites"].append(result)
        print(f"[eval] {name}: " + ", ".join(
            f"{k}={v}" for k, v in result.items()
            if isinstance(v, (int, float, str)) and k not in ("suite",)))
    out = RESULTS / f"report-{int(time.time())}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[eval] report written: {out}")


if __name__ == "__main__":
    asyncio.run(main())
