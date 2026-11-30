# Changelog

## Unreleased

### Added
- `--reply-in-thread` posts the finished report back into the Slack thread it came from
  (`chat.postMessage`; the token needs `chat:write`). The report is converted to Slack mrkdwn
  and escaped, so `<!channel>` in model output can't ping anyone. Link unfurling is off. Long
  reports are split into ordered replies on line boundaries. If posting fails, the report is
  saved as a local draft and the exit code is `5`.

### Security
- **The default `--redact secrets` let common secrets through to the model.** The generic
  `password|secret|token|api_key` rule needed a word boundary in front of the keyword, and
  `_` is a word character. So `DB_PASSWORD=…`, `AWS_SECRET_ACCESS_KEY=…`, `client_secret: …`,
  `GITHUB_TOKEN=…` and `AccountKey=…` were all sent verbatim. The keyword can now follow
  `_` or `-`.
- New patterns: `Authorization: Basic …`, GitLab (`glpat-` and friends), npm, PyPI and
  Hugging Face tokens.
- A value that a more specific rule has already replaced (e.g. `token: [JWT_1]`) is no
  longer replaced a second time as a generic secret.

### Fixed
- An unknown `--tz` printed a traceback. It's now a clean input error (exit 1).
- A Slack export with non-object items, `"text": null`, or `messages` that isn't a list
  crashed the parser.
- `--slack-channel` retries HTTP 429 and honours `Retry-After`. `users.info` is called once
  per participant, so busy channels hit the rate limit. A `users.info` reply without a user
  no longer raises `KeyError`.
- A thread longer than `MAX_PAGES` pages is now logged as truncated instead of being cut off
  silently.
- `--save-draft` never overwrites. Two runs in the same second used to share a filename.
- A non-integer or non-positive `INCIDENT_SCRIBE_MAX_TOKENS` / `_MAX_INPUT_TOKENS` is a clear
  error instead of a traceback.

## 1.1.0 — 2026-11

### Fixed
- **Crash on every fresh install.** `anthropic` 1.x and later reject `temperature=` on
  `messages.create()` with a `TypeError`, and the unpinned `anthropic>=0.39.0` dependency
  now resolves to 2.x. Sampling parameters are gone; the SDK is pinned to `>=2.4,<3`.
- Response text was read from `content[0]`, which is a thinking block on current models.
- Plain-text parsing used random message IDs and fell back to the wall clock, so the same
  thread produced different IDs and timestamps on every run (#2).
- Events citing message IDs that do not exist in the thread flowed into the report as
  "unknown time" (#1). They now get one corrective retry and are then dropped.

### Added
- Structured outputs on both calls; `--print-schema` and `schema/incident-report.schema.json` (#7).
- Local redaction of secrets (default) and PII (`--redact all`) before any LLM call (#4).
- Per-call input-token budget checked with the free `count_tokens` endpoint; over budget
  fails closed with exit code 3 (#5).
- `--slack-channel/--slack-ts`: pull a thread from the Slack API with a bot token (#6).
- `--tz` and `--date` for plain-text threads; midnight rollover handling.
- Server-side refusal fallback (`fallbacks: "default"`) on models that support it.
- Tests that drive the real Anthropic SDK through a mock transport, so SDK signature
  changes fail CI instead of users.

### Changed
- Default model `claude-sonnet-4-6` → `claude-sonnet-5-5`; effort is configurable
  (`INCIDENT_SCRIBE_EFFORT`, default `medium`); default `max_tokens` 16000.
- Timeline timestamps are resolved from cited message IDs instead of being copied by the model.
- Prompt version 2.0.0.

## 1.0.0

Initial release.
