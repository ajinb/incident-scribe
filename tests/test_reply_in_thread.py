"""--reply-in-thread: the report goes back to the Slack thread, safely."""

from __future__ import annotations

import pytest

from incident_scribe import cli
from incident_scribe.integrations import slack_api
from incident_scribe.patterns import compensating
from incident_scribe.schema import IncidentReport, TimelineEntry

REPORT = IncidentReport(
    summary="Checkout errors after deploy <!channel>",
    impact="5% of orders failed",
    timeline=[TimelineEntry(time="2026-11-30 10:00:00 UTC", event="deploy v42")],
    root_cause="Bad config **flag**",
    remediation="Rolled back",
    open_questions=["Why did canary miss it?"],
    lessons_learned=[],
)


def test_mrkdwn_conversion_and_escaping():
    text = slack_api.to_mrkdwn("# Incident Report\n\n**Summary** <!here> & co\n- item <@U1>")
    assert text.splitlines()[0] == "*Incident Report*"
    assert "*Summary* &lt;!here&gt; &amp; co" in text
    assert "• item &lt;@U1&gt;" in text
    assert "<!" not in text and "<@" not in text


def test_long_reports_are_split_on_line_boundaries():
    markdown = "\n".join(f"- line {i} " + "x" * 80 for i in range(200))
    posts = []

    def post(method, body, token):
        posts.append(body)
        return {"ok": True, "ts": str(len(posts))}

    stamps = slack_api.post_report("C1", "1.0", markdown, token="xoxb-t", post=post)
    assert len(stamps) == len(posts) > 1
    assert all(len(p["text"]) <= slack_api.MAX_MESSAGE_CHARS for p in posts)
    assert all(p["thread_ts"] == "1.0" and p["unfurl_links"] is False for p in posts)
    assert "\n".join(p["text"] for p in posts).count("line ") == 200


def test_a_giant_single_line_is_hard_split():
    assert all(len(c) <= 100 for c in slack_api._chunks("y" * 1050, limit=100))


def test_slack_error_names_how_far_it_got():
    calls = []

    def post(method, body, token):
        calls.append(1)
        return {"ok": True, "ts": "1"} if len(calls) == 1 else {"ok": False, "error": "ratelimited"}

    with pytest.raises(slack_api.SlackAPIError, match="after 1 of"):
        slack_api.post_report("C1", "1.0", "a\n" * 4000, token="xoxb-t", post=post)


def test_missing_token_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    with pytest.raises(slack_api.SlackAPIError, match="chat:write"):
        slack_api.post_report("C1", "1.0", "x")


# --------------------------------------------------------------------------- CLI


@pytest.fixture
def stub_pipeline(monkeypatch):
    from incident_scribe.schema import Message, MessageStream

    stream = MessageStream(
        messages=[
            Message(
                id="m1", actor="a", timestamp="2026-11-30T10:00:00Z", text="deploy broke checkout"
            )
        ],
        source_type="slack_api",
    )
    monkeypatch.setattr(cli, "fetch_thread", lambda channel, ts: stream)
    monkeypatch.setattr(cli, "generate_report_from_stream", lambda s, redact: REPORT)


def test_cli_posts_the_report_into_the_thread(stub_pipeline, monkeypatch, capsys):
    posted = {}

    def fake_post(channel, ts, markdown):
        posted.update(channel=channel, ts=ts, markdown=markdown)
        return ["1.1", "1.2"]

    monkeypatch.setattr(cli, "post_report", fake_post)
    cli.main(
        ["--slack-channel", "C9", "--slack-ts", "1.0", "--reply-in-thread", "--format", "json"]
    )
    assert posted["channel"] == "C9" and posted["ts"] == "1.0"
    assert posted["markdown"].startswith("# Incident Report")  # markdown even with --format json
    assert "2 message(s)" in capsys.readouterr().err


def test_cli_saves_a_draft_when_posting_fails(stub_pipeline, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(compensating, "DRAFTS_DIR", tmp_path / "drafts")

    def boom(channel, ts, markdown):
        raise slack_api.SlackAPIError("chat.postMessage failed: not_in_channel")

    monkeypatch.setattr(cli, "post_report", boom)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--slack-channel", "C9", "--slack-ts", "1.0", "--reply-in-thread"])
    assert exc.value.code == cli.EXIT_POST
    (draft,) = (tmp_path / "drafts").iterdir()
    assert "Checkout errors" in draft.read_text()
    assert str(draft) in capsys.readouterr().err


def test_reply_in_thread_requires_a_slack_source(tmp_path):
    thread = tmp_path / "t.txt"
    thread.write_text("[10:00] a: hi")
    with pytest.raises(SystemExit) as exc:
        cli.main(["--thread", str(thread), "--reply-in-thread"])
    assert exc.value.code == 2
