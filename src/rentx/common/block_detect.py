from __future__ import annotations

from dataclasses import dataclass

BLOCK_TEXT_PATTERNS = (
    "press & hold to confirm",
    "press and hold",
    "before we continue",  # Zillow / PerimeterX challenge headline
    "verify you are human",
    "are you a robot",
    "checking your browser before accessing",
    "please enable cookies",
)

# Specific challenge-page markers. These are unique to challenge / interstitial
# pages and won't match against normal pages that merely embed an anti-bot SDK
# (e.g. a reCAPTCHA public-key config baked into a normal product page).
BLOCK_HTML_MARKERS = (
    'id="px-captcha"',
    'id="challenge-form"',
    'id="challenge-running"',
    'class="cf-error-details"',
    'data-pxcaptcha',
    '_pxAction',
    '<title>just a moment',
    '<title>access denied',
    '<title>attention required',
    '<title>captcha',
    '<title>robot or human',
)

BLOCK_STATUS_CODES = frozenset({403, 429, 503})


@dataclass(slots=True, frozen=True)
class BlockSignal:
    blocked: bool
    reason: str

    @classmethod
    def clear(cls) -> "BlockSignal":
        return cls(False, "")


def detect_block(*, status: int | None, html: str | None, url: str | None = None) -> BlockSignal:
    if status is not None and status in BLOCK_STATUS_CODES:
        return BlockSignal(True, f"http_{status}")
    if html:
        lower = html.lower()
        # Decode the most common HTML entities so patterns containing literal
        # punctuation (e.g. "press & hold") match HTML that uses &amp;.
        normalized = (
            lower.replace("&amp;", "&").replace("&#38;", "&").replace("&nbsp;", " ")
        )
        for marker in BLOCK_HTML_MARKERS:
            if marker in lower:
                return BlockSignal(True, f"marker:{marker}")
        for pat in BLOCK_TEXT_PATTERNS:
            if pat in normalized:
                return BlockSignal(True, f"text:{pat}")
    if url and any(seg in url.lower() for seg in ("/captcha", "/challenge", "/sorry")):
        return BlockSignal(True, "url_segment")
    return BlockSignal.clear()
