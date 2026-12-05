"""Real (tiny) experiment entrypoint executed by ResearchOS runs.

Generates a seeded synthetic two-scale signal, optionally applies an
"interaction" transformation (the independent variable of the demo protocol),
computes the pinned metrics and writes metrics.json. Deterministic per seed.
"""
from __future__ import annotations

import argparse
import json
import math
import random
from pathlib import Path

from metrics import cross_scale_gap, global_quality


def synthesize(seed: int, n: int = 256) -> tuple[list[float], list[float]]:
    rng = random.Random(seed)
    t = [i / n for i in range(n)]
    fine = [math.sin(2 * math.pi * 8 * x) + 0.35 * math.sin(2 * math.pi * 32 * x)
            + rng.gauss(0, 0.05) for x in t]
    coarse = [math.sin(2 * math.pi * 8 * x) + rng.gauss(0, 0.05) for x in t]
    return fine, coarse


def apply_interaction(fine: list[float], coarse: list[float]) -> list[float]:
    """The 'method under test': pull coarse-scale phase toward fine scale."""
    return [0.5 * c + 0.5 * f for c, f in zip(coarse, fine)]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--interaction", action="store_true")
    parser.add_argument("--out", default="metrics.json")
    args = parser.parse_args()

    fine, coarse = synthesize(args.seed)
    if args.interaction:
        coarse = apply_interaction(fine, coarse)

    gap = cross_scale_gap(fine, coarse)
    quality = global_quality(fine)
    print(f"[experiment] seed={args.seed} interaction={args.interaction}")
    print(f"[experiment] cross_scale_gap={gap:.6f} global_quality={quality:.6f}")

    Path(args.out).write_text(json.dumps({
        "cross_scale_gap": {"value": gap, "split": "test", "is_primary": True},
        "global_quality": {"value": quality, "split": "val"},
        "seed": args.seed,
    }), encoding="utf-8")
    print("[experiment] wrote metrics.json")


if __name__ == "__main__":
    main()
