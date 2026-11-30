"""Regression tests for the 2026-11 review: redaction gaps, parser robustness,
Slack rate limiting, and draft overwrites."""

from __future__ import annotations

import email.message
import io
import json
import time
import urllib.error

import pytest

from incident_scribe import claude as claude_module
from incident_scribe.integrations import slack_api
from incident_scribe.parser import parse_plain_text, parse_slack_export
from incident_scribe.patterns import compensating
from incident_scribe.redact import redact

# --------------------------------------------------------------------------- redaction


@pytest.mark.parametrize(
    "text, secret",
    [
        ("set DB_PASSWORD=hunter22xx in the env", "hunter22xx"),
        ("AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI"),
        ("client_secret: s3cr3tvalue99", "s3cr3tvalue99"),
        ("export GITHUB_TOKEN=abcdef123456", "abcdef123456"),
        ("Authorization: Basic dXNlcjpwYXNzd29yZDEyMw==", "dXNlcjpwYXNzd29yZDEyMw"),
        # Vendor tokens are assembled at runtime so secret scanners (GitHub push
        # protection included) do not flag the fixtures themselves.
        ("gl" + "pat-" + "x1" * 12 + " leaked", "x1" * 12),
        ("AccountName=x;AccountKey=abcdEFGH1234ijklMNOP5678==;", "abcdEFGH1234"),
        ("np" + "m_" + "Z9" * 18 + " token", "Z9" * 18),
        ("h" + "f_" + "Qw" * 17 + " is mine", "Qw" * 17),
        ("x-api-key: 0123456789abcdef", "0123456789abcdef"),
    ],
)
def test_default_mode_redacts_prefixed_and_vendor_secrets(text: str, secret: str) -> None:
    assert secret not in redact(text)


@pytest.mark.parametrize(
    "text",
    [
        "max_tokens=16000",
        "passwordless login is enabled",
        "the secret sauce is caching",
        "tokens: 12",
    ],
)
def test_ordinary_prose_is_left_alone(text: str) -> None:
    assert redact(text) == text


def test_specific_placeholder_is_not_re_redacted_as_a_generic_secret() -> None:
    out = redact("token: eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4fw")
    assert out == "token: [JWT_1]"


@pytest.mark.parametrize("payload", ["a_" * 100_000, "-" * 200_000, "Basic " * 30_000])
def test_redaction_is_linear_on_adversarial_input(payload: str) -> None:
    started = time.perf_counter()
    redact(payload, "all")
    assert time.perf_counter() - started < 2.0


# --------------------------------------------------------------------------- parser


def test_unknown_timezone_is_a_value_error() -> None:
    with pytest.raises(ValueError, match="unknown timezone"):
        parse_plain_text("[10:00] alice: hi", tz="Mars/Olympus_Mons")


def test_slack_export_skips_non_object_items_and_null_text() -> None:
    data = json.dumps(
        [
            "junk",
            42,
            {
                "ts": "1700000000.0001",
                "user": "U1",
                "text": None,
                "reactions": ["x", {"name": "eyes"}],
            },
            {"ts": "1700000001.0001", "user": "U2", "text": "ok"},
        ]
    )
    stream = parse_slack_export(data)
    assert [m.text for m in stream.messages] == ["", "ok"]
    assert stream.messages[0].reactions == ["eyes"]


def test_slack_export_messages_must_be_a_list() -> None:
    with pytest.raises(ValueError):
        parse_slack_export(json.dumps({"messages": "nope"}))


# --------------------------------------------------------------------------- Slack API


def _http_429(retry_after: str = "2") -> urllib.error.HTTPError:
    headers = email.message.Message()
    headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://slack.com/api/x", 429, "Too Many", headers, io.BytesIO())


def test_http_get_retries_429_honouring_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    slept: list[float] = []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout):
        calls.append(1)
        if len(calls) < 3:
            raise _http_429("2")
        return Resp(b'{"ok": true}')

    monkeypatch.setattr(slack_api.urllib.request, "urlopen", fake_urlopen)
    assert slack_api._http_get("users.info", {}, "t", sleep=slept.append) == {"ok": True}
    assert slept == [2.0, 2.0]


def test_http_get_gives_up_with_a_slack_api_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def always_429(req, timeout):
        raise _http_429("1")

    monkeypatch.setattr(slack_api.urllib.request, "urlopen", always_429)
    with pytest.raises(slack_api.SlackAPIError):
        slack_api._http_get("users.info", {}, "t", sleep=lambda s: None)


def test_fetch_thread_tolerates_users_info_without_user() -> None:
    def fetch(method, params, token):
        if method == "conversations.replies":
            return {"ok": True, "messages": [{"ts": "1.0", "user": "U1", "text": "hi"}]}
        return {"ok": True}  # no "user" key

    stream = slack_api.fetch_thread("C1", "1.0", token="xoxb-test", fetch=fetch)
    assert stream.messages[0].actor == "U1"


def test_fetch_thread_warns_when_truncated(monkeypatch, caplog) -> None:
    monkeypatch.setattr(slack_api, "MAX_PAGES", 2)

    def fetch(method, params, token):
        return {
            "ok": True,
            "messages": [{"ts": "1.0", "text": "x"}],
            "response_metadata": {"next_cursor": "more"},
        }

    with caplog.at_level("WARNING"):
        slack_api.fetch_thread("C1", "1.0", token="xoxb-test", fetch=fetch, resolve_names=False)
    assert "first 2 messages" in caplog.text


# --------------------------------------------------------------------------- drafts and settings


def test_drafts_in_the_same_second_do_not_overwrite(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(compensating, "DRAFTS_DIR", tmp_path / "drafts")
    first = compensating.save_draft("one")
    second = compensating.save_draft("two")
    named = compensating.save_draft("three", filename=first.name)
    assert len({first, second, named}) == 3
    assert first.read_text() == "one" and second.read_text() == "two"


@pytest.mark.parametrize("value", ["lots", "-5", "0"])
def test_bad_integer_settings_are_clear_value_errors(monkeypatch, value: str) -> None:
    monkeypatch.setenv("INCIDENT_SCRIBE_MAX_TOKENS", value)
    with pytest.raises(ValueError, match="INCIDENT_SCRIBE_MAX_TOKENS"):
        claude_module.get_max_tokens()
