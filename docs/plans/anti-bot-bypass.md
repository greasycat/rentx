# Anti-bot & Human Bypass Strategy

Cross-cutting concern. Stages 1 and 2 hit anti-bot defenses (Zillow Press-and-Hold, Cloudflare, Google Maps fingerprinting). This doc lays out a layered approach: cheap tactics first, escalate only when blocked.

> **Scope.** Personal-use tool. Single-user volumes. The goal is to look like a normal browsing session, not to defeat enterprise-scale bot defenses. We will not implement scraper farms, rotating proxy pools, or CAPTCHA-solving services.

## Threats

| source | defense | symptom |
|---|---|---|
| Zillow | Press-and-Hold (PerimeterX), Cloudflare, rate limits | challenge page, 403, empty results |
| Google Maps | fingerprint detection, ToS-flavored throttling | sorry page, missing review pagination |
| ApartmentRatings | mild — UA filtering | 403 on default UA |

## Layered strategy

### Layer 1 — Look like a real browser
- Playwright + `playwright-stealth`.
- Persistent browser context per source under `data/browser/<source>/`.
- One real user profile per source; reuse across runs.
- Realistic viewport (1440×900), full feature set (WebGL, fonts).

### Layer 2 — Behave like a real human
- Randomized delays between actions (200–800ms) via `random.gauss`.
- Mouse movement before clicks (`page.mouse.move` to noisy waypoint).
- Scroll the result panel before parsing (forces lazy load + looks human).
- Idle pauses between page loads (2–6s).

### Layer 3 — Session reuse
- Save `storage_state.json` after a successful unblocked session.
- Reuse on next run; only refresh / rotate when a block is detected.
- Don't churn sessions — repeated fresh logins are themselves a signal.

### Layer 4 — Backoff & circuit break
- `tenacity` retries: exponential backoff w/ jitter, max 4 attempts.
- Circuit breaker per source: after 3 consecutive blocks in a window, abort that source for the run.
- Always log block events to `data/logs/<run_id>.jsonl` with screenshot + HTML.

### Layer 5 — Human-in-loop (last resort)
When a challenge is detected:
1. Pause Playwright in headed mode at the challenge page.
2. Notify the user via desktop notification (`plyer`) and optional Telegram bot.
3. User solves manually in the visible browser.
4. On success, save updated `storage_state.json`.
5. Resume the queue.

This is the README's "Human interaction to bypass check" feature. It is the deliberate escape hatch — not the primary path.

### Layer 6 — Proxies (documented, not default)
- Optional residential proxy via `PROXY_URL` env var.
- Off by default. Turning on = explicit user choice.
- Free/datacenter proxies are *worse* than direct connection on Zillow — don't use them.

## Detection signals

Treat any of these as "blocked":
- HTTP `403`, `429`, `503`.
- Page contains: `"Press & Hold to confirm"`, `"unusual traffic"`, `"verify you are human"`.
- Result list expected to have ≥ 1 item but has 0 (after a normal-looking page).
- URL post-navigation matches a known challenge path.

Centralize detection in `common/block_detect.py` so every scraper checks consistently.

## Forensic logging

On every block:
- Screenshot → `data/logs/<run_id>/blocks/<ts>.png`
- Full HTML → `.html`
- Request/response trace via Playwright tracing.

Lets us improve detection rules over time without re-triggering blocks.

## Configuration knobs

```yaml
anti_bot:
  headed: false  # set true for human-in-loop
  storage_state_dir: data/browser
  notify:
    desktop: true
    telegram_bot_token: null
    telegram_chat_id: null
  delays:
    min_action_ms: 200
    max_action_ms: 800
    page_idle_ms: [2000, 6000]
  circuit_breaker:
    consecutive_block_threshold: 3
  proxy:
    enabled: false
    url: null
```

## Tasks
1. `common/browser.py` — Playwright session factory w/ stealth + persistent context.
2. `common/block_detect.py` — block predicate + signal registry.
3. `common/notify.py` — desktop + telegram notifiers.
4. `common/human_pause.py` — pause/resume harness with storage-state save.
5. Hook block detection into every scraper before parse.
6. Write forensic capture on block (screenshot + HTML + trace).

## Verification
- Run search stage with deliberately bad UA (force a block) → confirm detection fires, log written.
- Run with `headed: true` and no storage state → confirm pause + notification + manual solve flow works end-to-end.
- Repeat run with saved storage state → no challenge.
