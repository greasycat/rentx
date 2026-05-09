from __future__ import annotations

import asyncio

import pytest

from rentx.common.akamai_wait import wait_for_unblock


class _FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status


class _FakePage:
    """Minimal Playwright-page stand-in: deterministic html-by-attempt."""

    def __init__(self, htmls: list[str], statuses: list[int] | None = None) -> None:
        self._htmls = list(htmls)
        self._statuses = list(statuses or [200] * len(htmls))
        self.url = "https://www.apartments.com/probe"
        self.gotos = 0

    async def goto(self, url: str, wait_until: str, timeout: int) -> _FakeResponse:
        self.gotos += 1
        return _FakeResponse(self._statuses.pop(0))

    async def wait_for_load_state(self, state: str, timeout: int) -> None:
        return None

    async def content(self) -> str:
        return self._htmls.pop(0)


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace asyncio.sleep so the 10-min waits don't actually wait."""

    async def _instant(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _instant)


async def test_unblocked_on_first_retry() -> None:
    page = _FakePage(["<html>real content goes here ok</html>"])
    html, unblocked = await wait_for_unblock(
        page, "https://example/x", log_tag="t", sleep_seconds=1, attempts=2
    )
    assert unblocked
    assert "ok" in html
    assert page.gotos == 1


async def test_still_blocked_after_two_attempts() -> None:
    blocked = "<title>Access Denied</title>"
    page = _FakePage([blocked, blocked])
    html, unblocked = await wait_for_unblock(
        page, "https://example/x", log_tag="t", sleep_seconds=1, attempts=2
    )
    assert not unblocked
    assert "Access Denied" in html
    assert page.gotos == 2


async def test_unblocked_on_second_retry() -> None:
    blocked = "<title>Access Denied</title>"
    page = _FakePage(
        [blocked, "<html>second wait worked</html>"]
    )
    html, unblocked = await wait_for_unblock(
        page, "https://example/x", log_tag="t", sleep_seconds=1, attempts=2
    )
    assert unblocked
    assert "second" in html
    assert page.gotos == 2
