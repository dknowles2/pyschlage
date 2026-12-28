"""Tests for scripts/release_notes.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

_PATH = Path(__file__).parent.parent / "scripts" / "release_notes.py"
_SPEC = importlib.util.spec_from_file_location("release_notes", _PATH)
assert _SPEC and _SPEC.loader
release_notes = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(release_notes)

CHANGELOG = """\
## What’s Changed
## 🐞 Bug fixes

* fix(ble): read the bolt position (closes #1) (#698) @someone

## 🧩 Dependency updates

* Build(deps): bump a from 1 to 2 (#715) [@dependabot[bot]](https://github.com/apps/dependabot)
* Build(deps): bump b from 1 to 2 (#656) [@dependabot[bot]](https://github.com/apps/dependabot), @someone
"""


def _client(stop_reason: str, text: str) -> mock.Mock:
    client = mock.Mock()
    client.beta.messages.create.return_value = SimpleNamespace(
        stop_reason=stop_reason,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=text),
        ],
    )
    return client


def _run(release: dict, client: mock.Mock, *flags: str) -> mock.Mock:
    pull = {"number": 698, "title": "fix", "body": None}
    with (
        mock.patch.object(
            release_notes,
            "gh_api",
            side_effect=lambda path, *a, **k: pull if "pulls" in path else release,
        ) as gh_api,
        mock.patch.object(release_notes.anthropic, "Anthropic", return_value=client),
        mock.patch("sys.argv", ["release_notes.py", "42", *flags]),
    ):
        release_notes.main()
    return gh_api


def test_without_dependabot() -> None:
    changes = release_notes.without_dependabot(CHANGELOG)
    assert changes == (
        "## 🐞 Bug fixes\n"
        "* fix(ble): read the bolt position (closes #1) (#698) @someone"
    )
    assert release_notes.pull_numbers(changes) == [698]


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_dependabot_merge_reuses_summary(tmp_path: Path, newline: str) -> None:
    # The previous draft had no dependency updates.
    old_changelog = CHANGELOG.split("## 🧩")[0]
    previous = tmp_path / "previous.md"
    old_notes = release_notes.compose("Old notes.", old_changelog)
    previous.write_bytes(old_notes.replace("\n", newline).encode())
    client = _client("end_turn", "New notes.")
    gh_api = _run(
        {"draft": True, "body": CHANGELOG}, client, "--previous", str(previous)
    )
    client.beta.messages.create.assert_not_called()
    assert json.loads(gh_api.call_args.kwargs["stdin"]) == {
        "body": release_notes.compose("Old notes.", CHANGELOG)
    }


@pytest.mark.parametrize(
    "previous_notes",
    [
        "",
        # The previous rewrite failed, so there is no summary.
        CHANGELOG,
        # A pull request was added.
        release_notes.compose("Old notes.", CHANGELOG.replace("#698", "#600")),
        # A pull request moved to a different section.
        release_notes.compose(
            "Old notes.", CHANGELOG.replace("🐞 Bug fixes", "⚠️ Breaking changes")
        ),
    ],
)
def test_other_changes_call_claude(tmp_path: Path, previous_notes: str) -> None:
    previous = tmp_path / "previous.md"
    previous.write_text(previous_notes)
    client = _client("end_turn", "New notes.")
    _run({"draft": True, "body": CHANGELOG}, client, "--previous", str(previous))
    client.beta.messages.create.assert_called_once()


def test_only_dependabot_does_not_call_claude() -> None:
    changelog = "## 🧩" + CHANGELOG.split("## 🧩")[1]
    client = _client("end_turn", "New notes.")
    gh_api = _run({"draft": True, "body": changelog}, client)
    client.beta.messages.create.assert_not_called()
    body = json.loads(gh_api.call_args.kwargs["stdin"])["body"]
    assert body.startswith(release_notes.MAINTENANCE_NOTES)


def test_summarize_ignores_thinking() -> None:
    client = _client("end_turn", " Notes. \n")
    assert release_notes.summarize(client, "prompt") == "Notes."


@pytest.mark.parametrize(
    ("stop_reason", "text"),
    [("refusal", ""), ("max_tokens", "Half a sent"), ("end_turn", " ")],
)
def test_summarize_rejects_unusable_reply(stop_reason: str, text: str) -> None:
    with pytest.raises(RuntimeError, match=stop_reason):
        release_notes.summarize(_client(stop_reason, text), "prompt")


def test_main_saves_summary_and_changelog() -> None:
    release = {"draft": True, "body": CHANGELOG}
    gh_api = _run(release, _client("end_turn", "Notes."))
    call = gh_api.call_args
    assert call.args[:3] == ("releases/42", "--method", "PATCH")
    # Only the body is sent, so the release stays a draft.
    assert json.loads(call.kwargs["stdin"]) == {
        "body": release_notes.compose("Notes.", CHANGELOG)
    }
    assert CHANGELOG.strip() in release_notes.compose("Notes.", CHANGELOG)


def test_main_dry_run_does_not_save(capsys: pytest.CaptureFixture[str]) -> None:
    release = {"draft": True, "body": CHANGELOG}
    gh_api = _run(release, _client("end_turn", "Notes."), "--dry-run")
    assert all("PATCH" not in call.args for call in gh_api.call_args_list)
    assert capsys.readouterr().out.startswith("Notes.")


@pytest.mark.parametrize(
    "release",
    [
        {"draft": False, "body": CHANGELOG},
        {"draft": True, "body": release_notes.compose("Notes.", CHANGELOG)},
    ],
)
def test_main_leaves_other_releases_alone(release: dict) -> None:
    client = _client("end_turn", "Notes.")
    with pytest.raises(SystemExit):
        _run(release, client)
    client.beta.messages.create.assert_not_called()
