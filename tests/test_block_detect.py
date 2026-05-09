from __future__ import annotations

from rentx.common.block_detect import detect_block


def test_clear_status_and_html() -> None:
    assert not detect_block(status=200, html="<html><body>hello</body></html>").blocked


def test_status_code_blocks() -> None:
    sig = detect_block(status=403, html="")
    assert sig.blocked
    assert sig.reason == "http_403"


def test_recaptcha_public_key_is_not_a_block() -> None:
    # Real Zillow page embeds GOOGLE_CAPTCHA_PUBLIC_KEY in JS config — must not block.
    html = '<html><script>var c={"GOOGLE_CAPTCHA_PUBLIC_KEY":"abc"}</script></html>'
    assert not detect_block(status=200, html=html).blocked


def test_perimeterx_challenge_blocks() -> None:
    sig = detect_block(status=200, html='<html><div id="px-captcha"></div></html>')
    assert sig.blocked
    assert "px-captcha" in sig.reason


def test_cloudflare_just_a_moment_blocks() -> None:
    sig = detect_block(status=200, html="<html><head><title>Just a moment...</title></head></html>")
    assert sig.blocked


def test_press_and_hold_challenge_blocks() -> None:
    sig = detect_block(status=200, html="<html><body>Press & Hold to confirm you're human</body></html>")
    assert sig.blocked


def test_press_and_hold_with_html_entity_ampersand() -> None:
    # Zillow renders the literal ampersand as &amp; — must still match.
    sig = detect_block(
        status=200,
        html="<html><body>Press &amp; Hold to confirm you are a human</body></html>",
    )
    assert sig.blocked


def test_zillow_before_we_continue_headline() -> None:
    html = (
        "<html><body><h1>Before we continue...</h1>"
        "<p>Press &amp; Hold to confirm you are a human (and not a bot).</p>"
        "</body></html>"
    )
    sig = detect_block(status=200, html=html)
    assert sig.blocked
