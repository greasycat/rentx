# 04 — Email Automation

## Goal
Send personalized initial inquiries to agents on the shortlist, track replies, and never spam.

## Inputs
- `data/processed/shortlist.csv` (from stage 3)
- Templates under `src/rentx/email/templates/`
- Sender config (`.env`): Gmail OAuth credentials or SMTP creds

## Outputs
- `data/state/outreach.sqlite` — sent log, reply log, status per listing
- Sent emails appear in user's Sent folder (real send) or `data/state/dry_run/*.eml` (dry run)

## Templating

Three Jinja2 templates:
- `initial.j2` — first contact
- `followup.j2` — sent N days later if no reply
- `decline.j2` — polite close after viewing decision

Merge fields: `agent_name, listing_name, listing_address, unit_price, my_name, my_move_in_date, my_questions[]`.

User-supplied identity goes in `config.yaml` under `email.sender`:
```yaml
email:
  sender:
    name: "Jane Doe"
    move_in_date: "2026-08-01"
    questions:
      - "Is the unit still available?"
      - "What is the security deposit?"
      - "Any move-in specials?"
```

## Sending

**Recommended: Gmail API (OAuth)**
- Threads stay on the user's Gmail account, replies tracked via watch/poll.
- One-time OAuth consent; refresh token stored in `.env`.
- Rate cap: respect Gmail per-user send quotas.

**Fallback: SMTP**
- App password + standard `smtplib`.
- No native thread tracking; rely on `Message-ID` + `In-Reply-To` + IMAP poll.

## Anti-spam discipline
- Throttle: max 1 send / 60s, randomized ±20s.
- Per-domain cap: 5 sends/day to any single agency domain.
- Plain-text + HTML alt parts.
- No tracking pixels; no link redirects.
- Footer: real name, phone (optional), CAN-SPAM-compliant unsubscribe note even though this is 1:1 (user can reply STOP).
- Subject line clearly states intent: "Inquiry: <listing name>".

## Reply tracking
- **Gmail API**: poll `users.messages.list` filtered by thread IDs we sent.
- **SMTP/IMAP**: poll INBOX for `In-Reply-To: <our message_id>`.
- Classifier (simple regex first):
  - `interested` — keywords: "yes", "available", "tour", "viewing"
  - `unavailable` — keywords: "rented", "no longer", "filled"
  - `question` — ends in `?` and not the above
  - `unknown` — fallback
- Stretch: small LLM classifier behind a flag.

## Human gate
- `--dry-run` writes `.eml` files to `data/state/dry_run/` instead of sending; user reviews then re-runs without flag.
- `--require-confirm` prompts y/N per email.
- First real send always defaults to dry-run + summary; explicit `--send` flag required to actually send.

## State machine per listing
```
none → drafted → sent → (reply ∈ {interested, unavailable, question}) → closed
                  ↓ (no reply after N days)
                  followup_sent → ...
```
Stored in `outreach.sqlite` table `outreach_events(listing_id, agent_id, event, ts, payload_json)`.

## Tasks
1. Outreach SQLite schema + DAO (`storage.py`).
2. Template loader + renderer (`templates.py`).
3. Sender abstraction (`sender.py`) with `GmailSender` and `SmtpSender` impls.
4. Throttle + per-domain cap (`throttle.py`).
5. Reply poller (`reply_poll.py`) + classifier (`classify.py`).
6. CLI: `rentx email send --shortlist shortlist.csv --dry-run`, `rentx email replies --since 7d`.
7. Tests: dry-run rendering snapshot, throttle simulation, classifier on labeled fixtures.

## Edge cases
- Agent has no email (`form_only`) → skip; surface in report under "manual contact needed".
- Bounce: capture from Gmail API or IMAP, mark `status=bounced`.
- User replies from a different address than the sent-to → match by thread ID.
- Multiple listings, same agent → group into one email if config flag set; default = separate.

## Verification
- `rentx email send --shortlist test_shortlist.csv --dry-run` produces `.eml` files for each row.
- Open one: verify merge fields filled, no stray `{{ }}`.
- Run real send to a single self-addressed test row.
- After replying to self, run `rentx email replies` and verify status updates.
