"""Theory & mechanism verification tools (spec §9.2, FR-013).

Real symbolic checks via SymPy plus seeded numeric counterexample search.
Every result records whether it is a formal proof; numeric evidence is always
labelled heuristic and scoped (§9.2). SymPy is an optional dependency: when
missing, tools return status=error with the reason instead of pretending.
"""
from __future__ import annotations

import random
from typing import Any

from domain.schemas.agent_io import TheoryCheck

try:
    import sympy as sp

    _HAS_SYMPY = True
except ImportError:  # pragma: no cover
    sp = None
    _HAS_SYMPY = False


def _no_sympy(check_type: str, statement: str) -> TheoryCheck:
    return TheoryCheck(
        check_type=check_type,  # type: ignore[arg-type]
        statement=statement, tool="sympy", status="error",
        result="SymPy 未安装，符号检查不可用；该结果不构成任何证明",
    )


def symbolic_simplify(expression: str, statement: str = "") -> TheoryCheck:
    if not _HAS_SYMPY:
        return _no_sympy("symbolic_simplification", statement or expression)
    try:
        expr = sp.sympify(expression)
        simplified = sp.simplify(expr)
        return TheoryCheck(
            check_type="symbolic_simplification", statement=statement or expression,
            tool="sympy", inputs={"expression": expression},
            result=str(simplified), status="passed",
            is_formal_proof=False,  # simplification is exact but not a proof of a claim
        )
    except Exception as exc:
        return TheoryCheck(
            check_type="symbolic_simplification", statement=statement or expression,
            tool="sympy", inputs={"expression": expression},
            result=f"符号化简失败: {exc}", status="error",
        )


def check_derivative(expression: str, variable: str, statement: str = "") -> TheoryCheck:
    if not _HAS_SYMPY:
        return _no_sympy("symbolic_simplification", statement or expression)
    try:
        expr = sp.sympify(expression)
        sym = sp.Symbol(variable)
        derivative = sp.diff(expr, sym)
        return TheoryCheck(
            check_type="symbolic_simplification",
            statement=statement or f"d({expression})/d{variable}",
            tool="sympy", inputs={"expression": expression, "variable": variable},
            result=str(derivative), status="passed", is_formal_proof=False,
        )
    except Exception as exc:
        return TheoryCheck(
            check_type="symbolic_simplification", statement=statement or expression,
            tool="sympy", inputs={"expression": expression},
            result=f"求导失败: {exc}", status="error",
        )


def verify_equality(lhs: str, rhs: str, statement: str = "") -> TheoryCheck:
    """Exact symbolic equality check — counts as a formal derivation step."""
    if not _HAS_SYMPY:
        return _no_sympy("symbolic_simplification", statement or f"{lhs} == {rhs}")
    try:
        diff = sp.simplify(sp.sympify(lhs) - sp.sympify(rhs))
        equal = diff == 0
        return TheoryCheck(
            check_type="symbolic_simplification",
            statement=statement or f"{lhs} == {rhs}",
            tool="sympy", inputs={"lhs": lhs, "rhs": rhs},
            result="相等（符号化简差为 0）" if equal else f"差为 {diff}，不相等",
            status="passed" if equal else "failed",
            is_formal_proof=equal,
        )
    except Exception as exc:
        return TheoryCheck(
            check_type="symbolic_simplification", statement=statement or f"{lhs} == {rhs}",
            tool="sympy", result=f"验证失败: {exc}", status="error",
        )


def numeric_counterexample(
    predicate_src: str,
    *,
    param_ranges: dict[str, tuple[float, float]] | None = None,
    samples: int = 2000,
    seed: int = 11,
    statement: str = "",
) -> TheoryCheck:
    """Seeded random search for a counterexample to `predicate_src`.

    predicate_src is a Python boolean expression over the parameters. A found
    counterexample is real evidence against the universal claim; NOT finding one
    proves nothing (status=inconclusive), and both outcomes are labelled as
    heuristic checks, never proofs (§9.2).
    """
    param_ranges = param_ranges or {"x": (-10.0, 10.0)}
    rng = random.Random(seed)
    names = sorted(param_ranges)
    allowed_builtins = {"abs": abs, "min": min, "max": max, "round": round}
    try:
        import math

        env_base: dict[str, Any] = {**allowed_builtins,
                                    **{k: getattr(math, k) for k in
                                       ("sin", "cos", "tan", "exp", "log", "sqrt", "pi", "e")}}
        code = compile(predicate_src, "<predicate>", "eval")
    except SyntaxError as exc:
        return TheoryCheck(
            check_type="numeric_counterexample", statement=statement or predicate_src,
            tool="numeric", inputs={"predicate": predicate_src, "seed": seed},
            result=f"谓词表达式语法错误: {exc}", status="error", seed=seed,
        )
    for _ in range(samples):
        point = {name: rng.uniform(*param_ranges[name]) for name in names}
        try:
            ok = bool(eval(code, {"__builtins__": {}}, {**env_base, **point}))  # noqa: S307
        except Exception:
            continue
        if not ok:
            return TheoryCheck(
                check_type="numeric_counterexample",
                statement=statement or f"反例搜索: {predicate_src}",
                tool="numeric",
                inputs={"predicate": predicate_src, "param_ranges": param_ranges,
                        "samples": samples},
                result=f"发现反例（seed={seed}）: " +
                       ", ".join(f"{k}={v:.6g}" for k, v in point.items()),
                status="failed", is_formal_proof=False, seed=seed,
            )
    return TheoryCheck(
        check_type="numeric_counterexample",
        statement=statement or f"反例搜索: {predicate_src}",
        tool="numeric",
        inputs={"predicate": predicate_src, "param_ranges": param_ranges,
                "samples": samples},
        result=f"{samples} 个随机样本（seed={seed}）内未发现反例；"
               "这不构成命题成立的证明",
        status="inconclusive", is_formal_proof=False, seed=seed,
    )


def aliasing_demo(seed: int = 11) -> TheoryCheck:
    """Canonical sampling-aliasing check from spec §9.2.

    Shows y[k]=x[mk] maps distinct frequencies to identical samples, while
    explicitly recording the scope: it does NOT imply every multiscale model
    loses information — extra high-frequency paths or priors may preserve it.
    """
    import math

    m = 4
    n = 8
    ks = range(n // m)
    f1, f2 = 1.0, 1.0 + m  # alias pair under stride-m sampling
    xs1 = [math.cos(2 * math.pi * f1 * t / n) for t in range(n)]
    xs2 = [math.cos(2 * math.pi * f2 * t / n) for t in range(n)]
    ys1 = [xs1[k * m] for k in ks]
    ys2 = [xs2[k * m] for k in ks]
    identical = all(abs(a - b) < 1e-9 for a, b in zip(ys1, ys2, strict=False))
    distinct = any(abs(a - b) > 1e-9 for a, b in zip(xs1, xs2, strict=False))
    ok = identical and distinct
    return TheoryCheck(
        check_type="numeric_counterexample",
        statement="采样不可辨识性：存在不同频率信号在步长 m 抽样下产生相同采样序列",
        tool="numeric", inputs={"m": m, "f1": f1, "f2": f2, "seed": seed},
        result=("构造成功：cos(2π·1·t/8) 与 cos(2π·5·t/8) 在 y[k]=x[4k] 下采样值完全相同，"
                "但原信号不同。适用范围：仅说明该抽样操作本身不可逆；"
                "不能据此断言所有多尺度生成模型必然损失信息（需检查高频旁路与先验）。")
        if ok else "构造失败",
        status="passed" if ok else "error",
        is_formal_proof=False, seed=seed,
    )
