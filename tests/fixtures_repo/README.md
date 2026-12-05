"""Fixture experiment repository (a real, runnable research script).

experiment.py computes a deterministic "cross_scale_gap" statistic from a
synthetic two-scale dataset (seeded). It is a genuine computation — the run
infrastructure executes it for real in the sandbox; nothing is hardcoded in
the platform. metrics.py holds the metric implementation whose hash is pinned
by the protocol (drift detection target).
"""
