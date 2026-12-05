"""Sanity checks run before experiments (§10.4)."""
import math

from metrics import cross_scale_gap


def test_metric_sanity():
    assert cross_scale_gap([1.0, 2.0], [1.0, 2.0]) == 0.0
    assert cross_scale_gap([2.0, 2.0], [1.0, 1.0]) > 0.5
    assert not math.isnan(cross_scale_gap([0.1], [0.2]))


if __name__ == "__main__":
    test_metric_sanity()
    print("sanity checks passed")
