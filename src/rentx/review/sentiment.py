from __future__ import annotations

from functools import lru_cache
from typing import Protocol


class Scorer(Protocol):
    def score(self, text: str) -> float: ...


class VaderScorer:
    """VADER compound score, normalized to [-1, 1]."""

    def __init__(self) -> None:
        from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

        self._analyzer = SentimentIntensityAnalyzer()

    def score(self, text: str) -> float:
        if not text:
            return 0.0
        return float(self._analyzer.polarity_scores(text)["compound"])


@lru_cache(maxsize=1)
def _default() -> VaderScorer:
    return VaderScorer()


def build_scorer(name: str = "vader") -> Scorer:
    if name == "vader":
        return _default()
    raise ValueError(f"unknown sentiment model: {name}")
