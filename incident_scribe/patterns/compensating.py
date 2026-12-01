"""Compensating transaction pattern for incident-scribe.

If a downstream post fails (e.g. writing to Confluence or Notion),
the draft is preserved locally so work is never lost.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

DRAFTS_DIR = Path(".incident-scribe") / "drafts"


def _write_new(text: str, suffix: str, filename: str | None) -> Path:
    """Write ``text`` to a file that did not exist before; never overwrite a draft.

    Two runs in the same second used to share a timestamped name, and the second
    silently replaced the first — the one outcome a "work is never lost" draft
    store must not have.
    """
    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    if filename is not None:
        stem, dot, ext = filename.rpartition(".")
        base, suffix = (stem, f".{ext}") if dot else (filename, "")
    else:
        base = "incident-report-" + datetime.now(tz=timezone.utc).strftime("%Y%m%d-%H%M%S")
    for n in range(1000):
        path = DRAFTS_DIR / (f"{base}{suffix}" if n == 0 else f"{base}-{n}{suffix}")
        try:
            with path.open("x", encoding="utf-8") as f:
                f.write(text)
            return path
        except FileExistsError:
            continue
    raise FileExistsError(f"could not find a free draft name for {base}{suffix}")


def save_draft(report_text: str, filename: str | None = None) -> Path:
    """Save a report draft to the local drafts directory.

    Returns the path where the draft was saved.
    """
    return _write_new(report_text, ".md", filename)


def save_draft_json(report_data: dict, filename: str | None = None) -> Path:
    """Save structured report data as JSON."""
    return _write_new(json.dumps(report_data, indent=2), ".json", filename)
