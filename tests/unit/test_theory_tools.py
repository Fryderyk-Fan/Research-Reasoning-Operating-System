"""Theory tool unit tests (§9.2, FR-013)."""
from __future__ import annotations

from agents.theory_tools import (
    aliasing_demo,
    numeric_counterexample,
    symbolic_simplify,
    verify_equality,
)


class TestSymbolic:
    def test_simplify(self):
        check = symbolic_simplify("(x**2 - 1)/(x - 1)")
        assert check.status == "passed"
        assert "x + 1" in check.result
        # simplification is exact computation, not a proof of a scientific claim
        assert check.is_formal_proof is False

    def test_equality_proof(self):
        check = verify_equality("(a+b)**2", "a**2 + 2*a*b + b**2")
        assert check.status == "passed"
        assert check.is_formal_proof is True  # exact symbolic derivation step

    def test_equality_refuted(self):
        check = verify_equality("x**2", "x**3")
        assert check.status == "failed"

    def test_invalid_expression_errors_honestly(self):
        check = symbolic_simplify(")(not valid((")
        assert check.status == "error"
        assert "不构成" in check.result or "失败" in check.result


class TestCounterexample:
    def test_finds_real_counterexample(self):
        # claim "x^2 > x for all x" is false in (0,1)
        check = numeric_counterexample("x**2 > x", param_ranges={"x": (0.0, 1.0)},
                                       samples=500, seed=7)
        assert check.status == "failed"
        assert check.is_formal_proof is False
        assert check.seed == 7

    def test_no_counterexample_is_inconclusive_not_proof(self):
        check = numeric_counterexample("x**2 >= 0", param_ranges={"x": (-10, 10)},
                                       samples=300, seed=3)
        assert check.status == "inconclusive"
        assert check.is_formal_proof is False
        assert "不构成" in check.result or "不能" in check.result

    def test_deterministic_under_seed(self):
        c1 = numeric_counterexample("x < 0.5", param_ranges={"x": (0, 1)}, seed=42)
        c2 = numeric_counterexample("x < 0.5", param_ranges={"x": (0, 1)}, seed=42)
        assert c1.result == c2.result


class TestAliasingDemo:
    def test_spec_9_2_example(self):
        check = aliasing_demo()
        assert check.status == "passed"
        assert check.is_formal_proof is False
        # scope limitation must be explicit (§9.2)
        assert "不能据此断言所有多尺度" in check.result
