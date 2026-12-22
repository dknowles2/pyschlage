# AGENTS.md

Guidance for AI coding agents working in this repository.

## What this is

`pyschlage` is a Python 3 library for the Schlage WiFi cloud service
(Encode, Encode Plus, Sense and Arrive locks). It also has an experimental
Bluetooth LE client (`pyschlage.ble`). It has no official relationship with
Schlage or Allegion. There is no application to run. The product is the
`pyschlage` package on PyPI.

## Setup

```sh
uv sync --group dev
uv run pre-commit install
```

(`scripts/setup` does the same thing. The devcontainer runs it.)

## Commands

Run all of these before you say that a change is done. CI runs all of them
on Python 3.11 and 3.12:

```sh
uv run coverage run -m pytest   # tests
uv run coverage report          # enforces the 100% coverage gate, see below
uv run ruff check .             # lint
uv run ruff format --check .    # formatting (use `ruff format .` to fix)
uv run mypy .                   # type checking
```

While you work, `uv run pytest -q` is sufficient. Before you finish, run
the `coverage` commands. `pyproject.toml` sets
`[tool.coverage.report] fail_under = 100`, so **CI fails if one line is not
covered**. New code needs tests. Do not use `# pragma: no cover` unless the
code really cannot run. Some existing lines use the pragma for this reason
only. Do not use it to skip tests.

To build the Sphinx docs locally:

```sh
uv pip install -r docs/requirements.txt
cd docs && python -m sphinx -b html . /tmp/out -W
```

## Conventions

- **Use dataclasses, not plain classes**, for all models of API data
  (`Lock`, `AccessCode`, `User`, `LockLog`, ...). Put a docstring for each
  public field on the line after the field, for example:

  ```python
  battery_level: int | None = None
  """The remaining battery level of the lock."""
  ```

  Do this for each new field. The generated API docs (`docs/api.rst`)
  show fields with `:undoc-members:`. A field without a docstring shows
  with no description, and there is no warning.

- **Use the Sphinx/reST docstring style**, not Google or NumPy style. Use
  `:param:`, `:type:`, `:raise:` and `:rtype:`. Methods that only support
  the public API (`from_json`, `to_json`, `request_path`) have
  `:meta private:`, so they do not show in the generated reference. Do the
  same for each new internal helper that has a docstring but is not part of
  the public API.

- **Write prose in plain English.** This applies to docs, docstrings and
  comments. Use short sentences, one idea in each sentence, and the active
  voice. Prefer common words to jargon. For technical text such as comments
  and docstrings, follow ASD-STE100 (Simplified Technical English) where
  possible.

- **Each new public type needs an entry in `docs/api.rst`.** You can add
  a dataclass that the public API uses (for example, as a field on `Lock`
  or `AccessCode`) and forget to add an `.. autoclass::` entry. Then it
  does not show in the docs. When you add or rename a type that a public
  method or attribute returns, check `docs/api.rst`.

- **Put `from __future__ import annotations`** at the top of modules that
  use `X | Y` unions or forward references, for Python 3.11
  compatibility.

- Methods that send network requests raise `pyschlage.exceptions.NotAuthorizedError`
  or `pyschlage.exceptions.UnknownError`. If a method can raise them,
  document both in `:raise:` (see `pyschlage/lock.py` for examples).
  A call on an object that is not authenticated yet raises
  `NotAuthenticatedError`. The docs for it are not consistent now:
  `AccessCode.save()` and `delete()` list it, but most `Lock` methods do
  not. Do the same as the nearby code in the file that you edit. Do not
  start a third convention.

- `ruff format` and `ruff check --fix` enforce import order and
  formatting. Import sorting (like isort) is on through
  `tool.ruff.lint.extend-select = ["I"]`. Do not format imports by hand.
  Run the tools.

## Commit / PR conventions

- Commit subjects and PR titles follow Conventional Commits:
  `fix(scope): ...`, `docs: ...`, `test: ...`, `ci: ...`, `feat: ...`.
  Look at recent merged PRs (`gh pr list --state merged`) for examples.
- PRs are labeled for release-drafter (`.github/release-drafter.yml`),
  which sorts the changelog by label. Common labels: `bug`,
  `enhancement`, `breaking`, `documentation`, `cleanup`, `dependencies`.
  When you open a PR, add the label that matches the change.
- Keep each PR to one logical change. Do not put unrelated fixes in one
  PR, also during a larger audit or sweep.
