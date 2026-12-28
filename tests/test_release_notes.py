"""Tests for scripts/release_notes.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path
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

PULL = {
    "number": 698,
    "title": "fix(ble): read the bolt position",
    "labels": [{"name": "bug"}],
    "files": [{"path": "pyschlage/ble/lock.py"}],
    "body": "The lock returned no state.\n",
}


def test_without_dependabot() -> None:
    changes = release_notes.without_dependabot(CHANGELOG)
    assert changes == (
        "## 🐞 Bug fixes\n"
        "* fix(ble): read the bolt position (closes #1) (#698) @someone"
    )
    assert release_notes.pull_numbers(changes) == [698]


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_dependabot_merge_reuses_summary(newline: str) -> None:
    # The previous draft had no dependency updates.
    previous = release_notes.assemble("Old notes.", CHANGELOG.split("## 🧩")[0])
    previous = previous.replace("\n", newline)
    assert release_notes.reusable_summary(CHANGELOG, previous) == "Old notes."


@pytest.mark.parametrize(
    "previous",
    [
        "",
        # Claude failed in the previous run, so there is no summary.
        CHANGELOG,
        # A pull request was added.
        release_notes.assemble("Old notes.", CHANGELOG.replace("#698", "#600")),
        # A pull request moved to a different section.
        release_notes.assemble(
            "Old notes.", CHANGELOG.replace("🐞 Bug fixes", "⚠️ Breaking changes")
        ),
    ],
)
def test_other_changes_need_claude(previous: str) -> None:
    assert release_notes.reusable_summary(CHANGELOG, previous) == ""


def test_only_dependabot_does_not_need_claude() -> None:
    changelog = "## 🧩" + CHANGELOG.split("## 🧩")[1]
    summary = release_notes.reusable_summary(changelog, "")
    assert summary == release_notes.MAINTENANCE_NOTES


def _run(capsys: pytest.CaptureFixture[str], *args: str | Path) -> str:
    with mock.patch("sys.argv", ["release_notes.py", *map(str, args)]):
        release_notes.main()
    return capsys.readouterr().out


def test_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    notes = tmp_path / "notes.md"
    notes.write_text(CHANGELOG)
    summary = tmp_path / "summary.md"
    summary.write_text("New notes.\n")
    final = tmp_path / "final.md"

    with mock.patch.object(release_notes, "fetch_pull", return_value=PULL) as fetch:
        collected = _run(capsys, "collect", notes)
    fetch.assert_called_once_with(698)
    assert "Labels: bug" in collected
    assert "- pyschlage/ble/lock.py" in collected
    assert "The lock returned no state." in collected

    final.write_text(_run(capsys, "assemble", summary, notes))
    assert final.read_text().startswith("New notes.\n\n<details>")
    assert CHANGELOG.strip() in final.read_text()

    assert _run(capsys, "reuse", notes, final) == "New notes."
    assert _run(capsys, "reuse", notes, notes) == ""
