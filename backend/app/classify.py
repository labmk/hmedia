"""Portable routing scores, hmkit contract/spec.md §11.

Source-issued centroids and training spreads make every pool and live item use
one model-bound basis. No item being scored changes that basis. HMC measures
thresholds and decides whether to copy; this module only computes margins.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

OTHER_PROMPTS = [
    "a photo", "a photo of people", "a selfie", "a family photo", "a landscape", "a city street",
    "a building", "a screenshot", "a document", "a receipt", "a car", "a pet", "a room interior",
    "фотография", "люди", "пейзаж", "документ", "скриншот",
]


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n else v


def unit_vector(value, dim: int) -> Optional[np.ndarray]:
    """Reject unavailable/malformed embeddings rather than fabricate a score."""
    if value is None:
        return None
    try:
        v = np.asarray(value, dtype=np.float64)
    except (ValueError, TypeError, OverflowError):
        return None
    if v.shape != (dim,) or not np.isfinite(v).all():
        return None
    norm = float(np.linalg.norm(v))
    return v / norm if np.isfinite(norm) and norm > 0 else None


def _sample(ids: list[int], skip: set[int], n: int) -> list[int]:
    """`n` ids spread evenly over the deployment, deterministic: the same item
    scores the same until the archive changes."""
    pool = [i for i in ids if i not in skip]
    if len(pool) <= n:
        return pool
    step = len(pool) / n
    return [pool[int(k * step)] for k in range(n)]


class NoExamples(ValueError):
    """Neither usable source examples nor prompt vectors are available."""


class EmbeddingsUnavailable(ValueError):
    """The active model could not supply usable text embeddings."""


def zero_shot(X: np.ndarray, prompts: np.ndarray, other: np.ndarray) -> np.ndarray:
    return (X @ prompts.T).max(axis=1) - (X @ other.T).max(axis=1)


def issue_basis(prompts: Optional[np.ndarray], other: Optional[np.ndarray],
                examples: Optional[np.ndarray], matrix: np.ndarray, ids: list[int],
                skip: set[int], model: str) -> dict:
    """Issue once from source data; skip only examples, never the scored item."""
    entry = {"model": model, "method": "zero-shot", "scales": {}}
    if examples is None or not len(examples):
        if prompts is None:
            raise NoExamples("no usable source examples or prompts")
        return entry
    c_r = _unit(examples.mean(axis=0, dtype=np.float64))
    if not np.any(c_r):
        if prompts is None:
            raise NoExamples("source examples have no usable centroid")
        return entry
    rest = [k for k, i in enumerate(ids) if i not in skip]
    c_o = _unit(matrix[rest].mean(axis=0, dtype=np.float64)) if rest else np.zeros_like(c_r)
    entry.update(method="few-shot", example_centroid=c_r.tolist(), other_centroid=c_o.tolist())
    if prompts is None:
        return entry
    index = {i: k for k, i in enumerate(ids)}
    others = matrix[[index[i] for i in _sample(ids, skip, len(examples))]]
    train = np.concatenate([examples, others]) if len(others) else examples
    sz = float(zero_shot(train, prompts, other).std())
    sf = float((train @ c_r - train @ c_o).std())
    if sz > 0 and sf > 0:
        entry.update(method="combined", scales={"zero_shot": sz, "few_shot": sf})
    elif sf == 0:
        entry = {"model": model, "method": "zero-shot", "scales": {}}
    return entry


def score_basis(X: np.ndarray, prompts: Optional[np.ndarray], other: Optional[np.ndarray],
                basis: dict) -> np.ndarray:
    """Use supplied centroids/scales as-is, without consulting a local corpus."""
    method = basis["method"]
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        if method == "zero-shot":
            values = zero_shot(X, prompts, other)
        else:
            c_r = np.asarray(basis["example_centroid"], dtype=np.float64)
            c_o = np.asarray(basis["other_centroid"], dtype=np.float64)
            values = X @ c_r - X @ c_o
            if method == "combined":
                values = values / basis["scales"]["few_shot"] + zero_shot(X, prompts, other) / basis["scales"]["zero_shot"]
    if not np.isfinite(values).all():
        raise ValueError("scoring basis produces non-finite scores")
    return values


def score(x: np.ndarray, prompts: Optional[np.ndarray], other: np.ndarray,
          examples: Optional[np.ndarray], matrix: np.ndarray, ids: list[int],
          skip: set[int]) -> float:
    """Compatibility helper for callers computing a source-local single margin."""
    basis = issue_basis(prompts, other, examples, matrix, ids, skip, "local")
    return float(score_basis(x[None, :], prompts, other, basis)[0])
