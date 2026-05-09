from __future__ import annotations

from rentx.review.sentiment import build_scorer


def test_vader_directionality() -> None:
    scorer = build_scorer("vader")
    pos = scorer.score("Wonderful staff, beautiful pool, loved every moment.")
    neg = scorer.score("Filthy roaches, broken AC, awful management.")
    neutral = scorer.score("It is an apartment with four walls.")
    assert -1.0 <= pos <= 1.0
    assert -1.0 <= neg <= 1.0
    assert pos > 0
    assert neg < 0
    assert abs(neutral) < abs(pos)


def test_vader_empty_text() -> None:
    scorer = build_scorer("vader")
    assert scorer.score("") == 0.0
