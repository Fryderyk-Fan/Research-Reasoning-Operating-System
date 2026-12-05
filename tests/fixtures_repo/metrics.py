"""Metric implementation pinned by experiment protocols (hash-checked)."""
from __future__ import annotations

import math


def cross_scale_gap(fine: list[float], coarse: list[float]) -> float:
    """Mean absolute difference between adjacent-scale second moments.

    A deliberately simple, fully deterministic statistic: for a pair of
    scale sequences it returns |E[fine^2] - E[coarse^2]| normalized.
    """
    if not fine or not coarse:
        raise ValueError("empty input")
    m_fine = sum(x * x for x in fine) / len(fine)
    m_coarse = sum(x * x for x in coarse) / len(coarse)
    return abs(m_fine - m_coarse) / (m_fine + m_coarse + 1e-12)


def global_quality(fine: list[float]) -> float:
    """Secondary reference metric: negative variance (higher = smoother)."""
    mean = sum(fine) / len(fine)
    var = sum((x - mean) ** 2 for x in fine) / len(fine)
    return -math.sqrt(var)
