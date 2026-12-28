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
    "author": {"login": "someone"},
    "labels": [{"name": "bug"}],
    "files": [{"path": "pyschlage/ble/lock.py"}],
    "body": "The lock returned no state.\n",
}


def test_pull_numbers() -> None:
    assert release_notes.pull_numbers(CHANGELOG) == [698, 715, 656]


def test_describe_pull_omits_dependabot_description() -> None:
    pull = PULL | {"author": {"login": "app/dependabot"}}
    described = release_notes.describe_pull(pull)
    assert "- pyschlage/ble/lock.py" in described
    assert "The lock returned no state." not in described


def _run(capsys: pytest.CaptureFixture[str], *args: str | Path) -> str:
    with mock.patch("sys.argv", ["release_notes.py", *map(str, args)]):
        release_notes.main()
    return capsys.readouterr().out


def test_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    notes = tmp_path / "notes.md"
    notes.write_text(CHANGELOG)
    summary = tmp_path / "summary.md"
    summary.write_text("New notes.\n")

    with mock.patch.object(release_notes, "fetch_pull", return_value=PULL) as fetch:
        collected = _run(capsys, "collect", notes)
    assert fetch.call_args_list == [mock.call(698), mock.call(715), mock.call(656)]
    assert "Labels: bug" in collected
    assert "- pyschlage/ble/lock.py" in collected
    assert "The lock returned no state." in collected

    final = _run(capsys, "assemble", summary, notes)
    assert final.startswith("New notes.\n\n<details>")
    assert CHANGELOG.strip() in final
