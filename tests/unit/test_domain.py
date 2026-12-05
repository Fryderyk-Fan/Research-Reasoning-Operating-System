"""Domain unit tests: enums, schemas, guards, policy (spec §19.1)."""
from __future__ import annotations

import pytest

from domain.enums import EpistemicStatus, EvidenceRelation, RiskLevel
from domain.policies.guards import can_transition, check_guard
from domain.policies.research_policy import (
    BudgetLimit,
    check_budget,
    requires_approval,
    risk_of,
)
from domain.schemas.agent_io import (
    EvidenceBundle,
    PremiseAudit,
    ProtocolBody,
)
from domain.enums import ResearchState


class TestEpistemicVocabulary:
    def test_epistemic_status_is_not_ordinal_axis(self):
        # §5.2: statuses are a vocabulary, not a ranking; all distinct
        values = [s.value for s in EpistemicStatus]
        assert len(values) == len(set(values))
        assert "invalidated_in_scope" in values
        assert "inconclusive" in values

    def test_evidence_relations(self):
        assert {r.value for r in EvidenceRelation} == {
            "supports", "challenges", "qualifies", "mentions", "requires", "unknown"}


class TestGuards:
    def test_critical_review_requires_question_and_material(self):
        assert not check_guard("advance_to_critical_review", {}).allowed
        assert not check_guard("advance_to_critical_review",
                               {"question_id": "q1"}).allowed
        assert check_guard("advance_to_critical_review",
                           {"question_id": "q1", "observation_ids": ["o1"]}).allowed

    def test_experiment_design_requires_testable_and_alternatives(self):
        assert not check_guard("advance_to_experiment_design",
                               {"testable_proposition": True}).allowed
        assert check_guard("advance_to_experiment_design",
                           {"testable_proposition": True,
                            "competing_explanations": ["alt"]}).allowed
        assert check_guard("advance_to_experiment_design",
                           {"testable_proposition": True,
                            "falsifiability_criteria": ["x"]}).allowed

    def test_hypothesis_update_requires_scope_and_review(self):
        # §19.4: negative results cannot become general invalidation without scope
        assert not check_guard("update_hypothesis_status",
                               {"evidence_refs": ["e1"]}).allowed
        assert check_guard("update_hypothesis_status",
                           {"evidence_refs": ["e1"], "scope": {"dataset": "d1"},
                            "review_record_id": "r1"}).allowed

    def test_unknown_guard_blocks(self):
        assert not check_guard("nonexistent", {}).allowed


class TestStateTransitions:
    def test_loops_allowed(self):
        assert can_transition(ResearchState.CRITICAL_REVIEW,
                              ResearchState.THEORY_INVESTIGATION)
        assert can_transition(ResearchState.INTERPRETATION,
                              ResearchState.HYPOTHESIS_FORMATION)

    def test_illegal_skip_blocked(self):
        assert not can_transition(ResearchState.OBSERVATION,
                                  ResearchState.EXECUTION)
        assert not can_transition(ResearchState.PROBLEM_FORMULATION,
                                  ResearchState.BELIEF_UPDATE)


class TestRiskPolicy:
    def test_risk_levels(self):
        assert risk_of("literature_search") == RiskLevel.R0
        assert risk_of("local_sandbox_run") == RiskLevel.R2
        assert risk_of("remote_gpu_job") == RiskLevel.R3
        assert risk_of("data_delete") == RiskLevel.R4
        # unknown actions default to cautious R2
        assert risk_of("something_new") == RiskLevel.R2

    def test_approval_requirements(self):
        assert not requires_approval("literature_search")
        assert requires_approval("local_sandbox_run")
        assert requires_approval("remote_gpu_job")
        assert requires_approval("data_delete")

    def test_budget(self):
        limits = BudgetLimit(gpu_hours=40)
        assert check_budget(10, limits) is None
        assert check_budget(41, limits) is not None


class TestSchemas:
    def test_premise_audit_roundtrip(self):
        audit = PremiseAudit(
            proposal_id="p1", phase="pre_design", premise_status="needs_evidence",
            checks=[{"check": "falsifiability", "finding": "missing",
                     "severity": "high"}],
        )
        assert audit.premise_status == "needs_evidence"

    def test_protocol_primary_metrics(self):
        body = ProtocolBody(
            research_purpose="区分假设",
            metrics={"primary": [{"id": "m1", "definition": "公式"}],
                     "secondary": [{"id": "m2", "definition": "参考"}]},
        )
        assert body.primary_metric_ids() == ["m1"]

    def test_evidence_bundle_score_is_not_confidence(self):
        bundle = EvidenceBundle(bundle_id="b1", query="q")
        assert bundle.supporting == []
        # score field documented as ranking-only; no confidence semantics
        assert "confidence" not in bundle.model_fields
