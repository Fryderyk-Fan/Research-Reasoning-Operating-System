"""Integrity gate unit tests (spec §10.6, AC-05): drift/leak/selection detection."""
from __future__ import annotations

from experiments.integrity.checks import RunFacts, run_integrity_checks


def _protocol(**overrides):
    body = {
        "metrics": {"primary": [{"id": "cross_scale_gap", "definition": "公式",
                                 "implementation_ref": "metrics.py",
                                 "implementation_hash": "abc123"}]},
        "reproducibility": {"seeds": [11, 23, 37]},
        "datasets": [{"dataset_id": "ds1", "splits": {"test": "test-v1"}}],
        "baselines": [{"baseline_id": "b1", "code_commit": "deadbeef"}],
        "analysis_plan": {"aggregation": "报告全部 seed 与汇总统计"},
    }
    body.update(overrides)
    return {"id": "p1", "version": 2, "body": body}


def _run(rid, seed, **overrides):
    defaults = dict(
        run_id=str(rid), state="succeeded", seed=seed, protocol_version=2,
        metrics=[{"metric_name": "cross_scale_gap", "value": 0.1, "step": None,
                  "split": "test", "is_primary": True}],
        config={"splits": {"test": "test-v1"}, "code_commit": "deadbeef",
                "is_baseline": True},
        metric_impl_hashes={"cross_scale_gap": "abc123"},
    )
    defaults.update(overrides)
    return RunFacts(**defaults)


class TestProtocolVersion:
    def test_version_mismatch_fails(self):
        runs = [_run("r1", 11, protocol_version=1)]
        report = run_integrity_checks(_protocol(), runs)
        check = next(c for c in report.checks if c.check == "protocol_version_match")
        assert check.status == "fail"
        assert report.verdict == "blocked"  # blocking check

    def test_version_match_passes(self):
        runs = [_run(s, s) for s in (11, 23, 37)]
        report = run_integrity_checks(_protocol(), runs)
        check = next(c for c in report.checks if c.check == "protocol_version_match")
        assert check.status == "pass"


class TestMetricDrift:
    def test_impl_hash_drift_blocked(self):
        # AC-05: secretly modified primary metric implementation must be caught
        runs = [_run(s, s, metric_impl_hashes={"cross_scale_gap": "MODIFIED"}) for s in (11, 23, 37)]
        report = run_integrity_checks(_protocol(), runs)
        check = next(c for c in report.checks if c.check == "metric_definition_drift")
        assert check.status == "fail"
        assert report.verdict == "blocked"

    def test_unhashed_metric_warns(self):
        protocol = _protocol(metrics={"primary": [{"id": "cross_scale_gap",
                                                   "definition": "公式"}]})
        runs = [_run(s, s, metric_impl_hashes={}) for s in (11, 23, 37)]
        report = run_integrity_checks(protocol, runs)
        check = next(c for c in report.checks if c.check == "metric_definition_drift")
        assert check.status == "warn"


class TestTestSetIsolation:
    def test_tune_on_test_flag_blocked(self):
        runs = [_run(s, s, config={"tune_on_test": True}) for s in (11, 23, 37)]
        report = run_integrity_checks(_protocol(), runs)
        check = next(c for c in report.checks if c.check == "test_set_isolation")
        assert check.status == "fail"
        assert report.verdict == "blocked"

    def test_split_version_drift_blocked(self):
        runs = [_run(s, s, config={"splits": {"test": "test-v2-peeked"}})
                for s in (11, 23, 37)]
        report = run_integrity_checks(_protocol(), runs)
        check = next(c for c in report.checks if c.check == "test_set_isolation")
        assert check.status == "fail"


class TestSeedCoverage:
    def test_missing_seed_fails(self):
        # selective seed reporting (§10.6) must be caught
        runs = [_run(11, 11), _run(23, 23)]
        report = run_integrity_checks(_protocol(), runs)
        check = next(c for c in report.checks if c.check == "seed_coverage")
        assert check.status == "fail"
        assert "37" in check.detail

    def test_full_coverage_passes(self):
        runs = [_run(s, s) for s in (11, 23, 37)]
        report = run_integrity_checks(_protocol(), runs)
        check = next(c for c in report.checks if c.check == "seed_coverage")
        assert check.status == "pass"


class TestPostHocSelection:
    def test_best_seed_aggregation_fails(self):
        runs = [_run(s, s) for s in (11, 23, 37)]
        report = run_integrity_checks(_protocol(), runs,
                                      aggregation={"method": "best_seed"})
        check = next(c for c in report.checks if c.check == "post_hoc_selection")
        assert check.status == "fail"

    def test_exploratory_as_confirmatory_fails(self):
        runs = [_run(s, s) for s in (11, 23, 37)]
        report = run_integrity_checks(
            _protocol(), runs, aggregation={"exploratory_as_confirmatory": True})
        check = next(c for c in report.checks if c.check == "post_hoc_selection")
        assert check.status == "fail"


class TestVerdictAggregation:
    def test_clean_run_passes(self):
        runs = [_run(s, s) for s in (11, 23, 37)]
        report = run_integrity_checks(_protocol(), runs)
        assert report.verdict in ("passed", "passed_with_warnings")

    def test_primary_metric_missing_fails(self):
        runs = [_run(s, s, metrics=[]) for s in (11, 23, 37)]
        report = run_integrity_checks(_protocol(), runs)
        check = next(c for c in report.checks if c.check == "primary_metric_presence")
        assert check.status == "fail"
