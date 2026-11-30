"""Pull a thread straight from Slack with a bot token — no export file needed.

Uses ``conversations.replies`` (paginated) and, when the token has
``users:read``, ``users.info`` to turn user IDs into display names. Requires a
bot token (``xoxb-…``) with ``channels:history`` (or ``groups:history`` for
private channels) in ``SLACK_BOT_TOKEN``. Posting the report back into the
thread (``post_report``) also needs ``chat:write``.

Stdlib only: one HTTPS call per page is not worth a dependency.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from ..parser import parse_slack_export
from ..schema import MessageStream

SLACK_API = "https://slack.com/api/"
MAX_PAGES = 50  # 50 × 200 messages is a long incident; stop rather than loop forever
MAX_RATE_LIMIT_RETRIES = 3
MAX_RETRY_AFTER_SECONDS = 60.0

log = logging.getLogger(__name__)

Fetch = Callable[[str, dict[str, str], str], dict[str, Any]]


class SlackAPIError(RuntimeError):
    pass


def _retry_after(err: urllib.error.HTTPError) -> float:
    try:
        return min(float(err.headers.get("Retry-After", "1")), MAX_RETRY_AFTER_SECONDS)
    except (TypeError, ValueError):
        return 1.0


def _http_get(
    method: str, params: dict[str, str], token: str, *, sleep: Callable[[float], None] = time.sleep
) -> dict[str, Any]:
    url = SLACK_API + method + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    return _send(req, method, sleep)


def _http_post_json(
    method: str, body: dict[str, Any], token: str, *, sleep: Callable[[float], None] = time.sleep
) -> dict[str, Any]:
    req = urllib.request.Request(
        SLACK_API + method,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        },
        method="POST",
    )
    return _send(req, method, sleep)


def _send(
    req: urllib.request.Request, method: str, sleep: Callable[[float], None]
) -> dict[str, Any]:
    for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 - fixed https host
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            # users.info is Tier 4 and is called once per participant, so a
            # busy incident channel hits 429 routinely. Honour Retry-After.
            if e.code != 429 or attempt == MAX_RATE_LIMIT_RETRIES:
                raise SlackAPIError(f"{method} failed: HTTP {e.code}") from e
            sleep(_retry_after(e))
    raise SlackAPIError(f"{method} failed: rate limited")  # pragma: no cover


def fetch_thread(
    channel: str,
    thread_ts: str,
    *,
    token: str | None = None,
    fetch: Fetch = _http_get,
    resolve_names: bool = True,
) -> MessageStream:
    token = token or os.environ.get("SLACK_BOT_TOKEN", "")
    if not token:
        raise SlackAPIError("Set SLACK_BOT_TOKEN to a bot token with channels:history.")

    items: list[dict[str, Any]] = []
    cursor = ""
    for _ in range(MAX_PAGES):
        params = {"channel": channel, "ts": thread_ts, "limit": "200"}
        if cursor:
            params["cursor"] = cursor
        page = fetch("conversations.replies", params, token)
        if not page.get("ok"):
            raise SlackAPIError(f"conversations.replies failed: {page.get('error', 'unknown')}")
        items.extend(page.get("messages", []))
        cursor = (page.get("response_metadata") or {}).get("next_cursor", "")
        if not cursor:
            break
    else:
        log.warning(
            "thread has more than %d pages; the report covers the first %d messages only",
            MAX_PAGES,
            len(items),
        )

    if resolve_names:
        names: dict[str, str] = {}
        for item in items:
            uid = item.get("user")
            if not uid or uid in names:
                continue
            info = fetch("users.info", {"user": uid}, token)
            user = info.get("user") if info.get("ok") else None
            if isinstance(user, dict):
                profile = user.get("profile") or {}
                names[uid] = profile.get("display_name") or user.get("name") or uid
            else:
                names[uid] = uid  # missing users:read scope is not fatal
        for item in items:
            if item.get("user") in names:
                item["user_name"] = names[item["user"]]

    stream = parse_slack_export(json.dumps(items))
    return MessageStream(messages=stream.messages, source_type="slack_api")


# ---------------------------------------------------------------------------- posting

#: Slack accepts up to 40,000 characters of `text` but renders long messages
#: poorly; reports are split on line boundaries into chunks this size.
MAX_MESSAGE_CHARS = 3_500

Post = Callable[[str, dict[str, Any], str], dict[str, Any]]


def _escape(text: str) -> str:
    """Escape Slack control characters.

    The report is model output written from thread text; `<!channel>` or
    `<https://evil|runbook>` in it must render as text, not as a mention or a
    disguised link. https://api.slack.com/reference/surfaces/formatting#escaping
    """
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_mrkdwn(markdown: str) -> str:
    """Convert the report's Markdown to Slack mrkdwn (headings, bold, bullets)."""
    out = []
    for line in markdown.splitlines():
        line = _escape(line)
        stripped = line.lstrip()
        if stripped.startswith("#"):
            out.append("*" + stripped.lstrip("#").strip() + "*")
            continue
        line = line.replace("**", "*")
        if stripped.startswith("- "):
            line = line[: len(line) - len(stripped)] + "• " + stripped[2:]
        out.append(line)
    return "\n".join(out)


def _chunks(text: str, limit: int = MAX_MESSAGE_CHARS) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.splitlines():
        while len(line) > limit:  # a single giant line: hard-split it
            if current:
                chunks.append("\n".join(current))
                current, size = [], 0
            chunks.append(line[:limit])
            line = line[limit:]
        if size + len(line) + 1 > limit and current:
            chunks.append("\n".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks or [""]


def post_report(
    channel: str,
    thread_ts: str,
    markdown: str,
    *,
    token: str | None = None,
    post: Post = _http_post_json,
) -> list[str]:
    """Post the report as threaded replies under `thread_ts`. Returns message timestamps.

    Long reports are split into several replies, in order. Link and media
    unfurling is off so a URL in the report cannot pull a preview card into
    the incident channel.
    """
    token = token or os.environ.get("SLACK_BOT_TOKEN", "")
    if not token:
        raise SlackAPIError("Set SLACK_BOT_TOKEN to a bot token with chat:write.")
    posted: list[str] = []
    for chunk in _chunks(to_mrkdwn(markdown)):
        reply = post(
            "chat.postMessage",
            {
                "channel": channel,
                "thread_ts": thread_ts,
                "text": chunk,
                "mrkdwn": True,
                "unfurl_links": False,
                "unfurl_media": False,
            },
            token,
        )
        if not reply.get("ok"):
            raise SlackAPIError(
                f"chat.postMessage failed: {reply.get('error', 'unknown')}"
                + (f" (after {len(posted)} of the report's parts were posted)" if posted else "")
            )
        posted.append(str(reply.get("ts", "")))
    return posted
