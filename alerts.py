"""🚨 Security alerts: always written to a file, optionally pushed to Telegram.

The file is the part that must never fail — it works offline, needs no account,
and survives a blocked network. Telegram is a best-effort extra on top.
"""
from __future__ import annotations

import os
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ALERT_LOG = os.environ.get("ALERT_LOG", os.path.join(HERE, "alerts.log"))

# Events worth waking up for. Anything else stays in the normal audit log.
URGENT = {
    "login_owner",        # someone signed in as owner — that should only be you
    "2fa_failed",
    "2fa_recovery_used",
    "2fa_disabled",
    "login_blocked",      # rate limiter kicked in: brute force in progress
    "logout_all",
    "panic_readonly",
    "panic_lockdown",
    "panic_off",
    "panic_normal",
}
IMPORTANT = {
    "signup",             # a new driver asked for an account
    "password_reset",
    "password_changed",
}


def _write(line: str) -> None:
    """Append to the alert file. Never raises: an alert must not break a request."""
    try:
        with open(ALERT_LOG, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def telegram_call(method: str, payload: dict, timeout: float = 5):
    """Call one Bot API method and return Telegram's JSON reply. Never raises; None when unset
    or unreachable. The token is only in the URL: never logged (the error text can contain it)."""
    token = os.environ.get("TELEGRAM_TOKEN")
    if not token:
        return None
    import owner_ai
    payload = owner_ai.scrub(payload)                 # nothing Arabic is ever sent (owner_ai.scrub)
    try:
        import requests
        reply = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=timeout).json()
        return reply if isinstance(reply, dict) else None
    except Exception:
        _write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  [!] telegram {method} failed")
        return None


def telegram_api(method: str, payload: dict):
    """Call one Bot API method. Never raises. Falsy unless Telegram answered ok; when ok, its
    "result" (a sent message: {"message_id": ...}) or True."""
    reply = telegram_call(method, payload)
    if not (reply and reply.get("ok")):
        return False
    return reply.get("result") or True


TELEGRAM_LIMIT = 4000      # Telegram refuses messages over 4096 characters; keep a margin


def split_text(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Pieces of at most `limit` characters, cut between lines (a blank line first, so report
    sections stay whole when they can); a single line longer than that is cut where it must."""
    out, cur = [], ""
    for para in text.split("\n\n"):
        block = para if not cur else cur + "\n\n" + para
        if len(block) <= limit:
            cur = block
            continue
        if cur:
            out.append(cur)
        cur = ""
        for line in para.split("\n"):
            while len(line) > limit:                     # one huge line: hard cut
                if cur:
                    out.append(cur)
                    cur = ""
                out.append(line[:limit])
                line = line[limit:]
            nxt = line if not cur else cur + "\n" + line
            if len(nxt) <= limit:
                cur = nxt
            else:
                out.append(cur)
                cur = line
    if cur:
        out.append(cur)
    return out


def _telegram(text: str, buttons: list | None = None):
    """Best-effort push to the owner. Silently skipped if unset or unreachable (blocked, offline).
    buttons: one row of inline buttons [{"text", "callback_data"}] (GPS agent suggestions).
    Truthy only when Telegram answered ok (the daily report retries otherwise): the sent message."""
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not chat_id:
        return False
    payload = {"chat_id": chat_id, "text": text}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": [buttons]}
    return telegram_api("sendMessage", payload)


def notify(event: str, ip: str = "", who: str = "", detail: str = "") -> None:
    """Called for every audited event; only urgent/important ones raise an alert."""
    if event in URGENT:
        level = "URGENT"
    elif event in IMPORTANT:
        level = "INFO"
    else:
        return                       # everyday activity: audit log only

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"{stamp}  [{level}] {event}  ip={ip or '?'}  who={who or '?'}"
    if detail:
        line += f"  {detail}"
    _write(line)

    if level == "URGENT":
        _telegram(f"🔴 {event}\n{stamp}\nip: {ip or '?'}\nwho: {who or '?'}"
                  + (f"\n{detail}" if detail else ""))


def recent(limit: int = 30) -> list:
    """Last alerts, newest first — for a quick look from the dashboard."""
    try:
        with open(ALERT_LOG) as f:
            return [line.rstrip() for line in f.readlines()[-limit:]][::-1]
    except OSError:
        return []
