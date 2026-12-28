#!/usr/bin/env python3
"""Prepare the release notes for Claude, and make the final notes.

The Release Drafter workflow uses this script. Release Drafter writes a list of
the merged pull requests. Claude Code writes a summary of them. The final notes
have the summary first and the full list below it.

Usage::

    python3 scripts/release_notes.py collect <notes>
    python3 scripts/release_notes.py assemble <summary> <notes>

``collect`` prints the pull requests for Claude to read. It uses the ``gh``
command, which reads ``GH_TOKEN``. ``assemble`` prints the final notes.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys


def pull_numbers(changelog: str) -> list[int]:
    """Find the pull request numbers in a changelog."""
    return [int(n) for n in re.findall(r"^\* .*\(#(\d+)\)", changelog, re.MULTILINE)]


def describe_pull(pull: dict) -> str:
    """Format one pull request for Claude."""
    labels = ", ".join(label["name"] for label in pull["labels"]) or "none"
    files = "\n".join(f"- {f['path']}" for f in pull["files"])
    body = pull["body"].strip()
    # Dependabot descriptions are long changelogs from other projects.
    if pull["author"]["login"] == "app/dependabot":
        body = "(dependency update, description omitted)"
    return (
        f"# #{pull['number']}: {pull['title']}\n\n"
        f"Labels: {labels}\n\nFiles:\n{files}\n\n"
        f"Description:\n\n{body}\n"
    )


def fetch_pull(number: int) -> dict:
    """Get one pull request from GitHub."""
    fields = "number,title,author,labels,files,body"
    result = subprocess.run(
        ["gh", "pr", "view", str(number), "--json", fields],
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def assemble(summary: str, changelog: str) -> str:
    """Put the summary above the full changelog."""
    return (
        f"{summary.strip()}\n\n"
        "<details>\n<summary>Full changelog</summary>\n\n"
        f"{changelog.strip()}\n\n</details>\n"
    )


def main() -> None:
    """Run one command."""
    parser = argparse.ArgumentParser(description="Prepare and make release notes.")
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect", help="print the pull requests")
    collect.add_argument("notes", type=Path)
    build = commands.add_parser("assemble", help="print the final notes")
    build.add_argument("summary", type=Path)
    build.add_argument("notes", type=Path)
    args = parser.parse_args()

    notes = args.notes.read_text()
    if args.command == "collect":
        pulls = (fetch_pull(n) for n in pull_numbers(notes))
        output = "\n".join(describe_pull(pull) for pull in pulls)
    else:
        output = assemble(args.summary.read_text(), notes)
    sys.stdout.write(output)


if __name__ == "__main__":
    main()
