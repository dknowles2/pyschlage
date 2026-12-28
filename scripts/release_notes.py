#!/usr/bin/env python3
"""Prepare the release notes for Claude, and make the final notes.

The Release Drafter workflow uses this script. Release Drafter writes a list of
the merged pull requests. Claude Code writes a summary of them. The final notes
have the summary first and the full list below it.

Dependabot updates do not change the summary. If they are the only difference
from the previous draft, the workflow uses the previous summary again and does
not run Claude.

Usage::

    python3 scripts/release_notes.py reuse <notes> <previous-notes>
    python3 scripts/release_notes.py collect <notes>
    python3 scripts/release_notes.py assemble <summary> <notes>

``reuse`` prints a summary that does not need Claude, or prints nothing.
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

MAINTENANCE_NOTES = "This is a maintenance release. It only updates dependencies."

DETAILS_START = "<details>\n<summary>Full changelog</summary>"


def without_dependabot(changelog: str) -> str:
    """Remove the Dependabot entries, and the headings that are then empty."""
    lines: list[str] = []
    heading = ""
    for line in changelog.splitlines():
        if line.startswith("#"):
            heading = line
        elif line.startswith("* ") and "dependabot[bot]" not in line:
            if heading:
                lines.append(heading)
                heading = ""
            lines.append(line)
    return "\n".join(lines)


def pull_numbers(changelog: str) -> list[int]:
    """Find the pull request numbers in a changelog."""
    return [int(n) for n in re.findall(r"^\* .*\(#(\d+)\)", changelog, re.MULTILINE)]


def split_notes(notes: str) -> tuple[str, str]:
    """Split final notes into the summary and the full changelog.

    The summary is empty if the notes do not have one.
    """
    notes = "\n".join(notes.splitlines())
    summary, separator, changelog = notes.partition(DETAILS_START)
    return (summary.strip(), changelog) if separator else ("", notes)


def reusable_summary(changelog: str, previous_notes: str) -> str:
    """Get a summary that does not need Claude, or an empty string."""
    changes = without_dependabot(changelog)
    if not changes:
        return MAINTENANCE_NOTES
    summary, previous_changelog = split_notes(previous_notes)
    return summary if without_dependabot(previous_changelog) == changes else ""


def describe_pull(pull: dict) -> str:
    """Format one pull request for Claude."""
    labels = ", ".join(label["name"] for label in pull["labels"]) or "none"
    files = "\n".join(f"- {f['path']}" for f in pull["files"])
    return (
        f"# #{pull['number']}: {pull['title']}\n\n"
        f"Labels: {labels}\n\nFiles:\n{files}\n\n"
        f"Description:\n\n{pull['body'].strip()}\n"
    )


def fetch_pull(number: int) -> dict:
    """Get one pull request from GitHub."""
    fields = "number,title,labels,files,body"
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
        f"{summary.strip()}\n\n{DETAILS_START}\n\n{changelog.strip()}\n\n</details>\n"
    )


def main() -> None:
    """Run one command."""
    parser = argparse.ArgumentParser(description="Prepare and make release notes.")
    commands = parser.add_subparsers(dest="command", required=True)
    reuse = commands.add_parser("reuse", help="print a summary that is still correct")
    reuse.add_argument("notes", type=Path)
    reuse.add_argument("previous", type=Path)
    collect = commands.add_parser("collect", help="print the pull requests")
    collect.add_argument("notes", type=Path)
    build = commands.add_parser("assemble", help="print the final notes")
    build.add_argument("summary", type=Path)
    build.add_argument("notes", type=Path)
    args = parser.parse_args()

    notes = args.notes.read_text()
    if args.command == "reuse":
        output = reusable_summary(notes, args.previous.read_text())
    elif args.command == "collect":
        numbers = pull_numbers(without_dependabot(notes))
        output = "\n".join(describe_pull(fetch_pull(n)) for n in numbers)
    else:
        output = assemble(args.summary.read_text(), notes)
    sys.stdout.write(output)


if __name__ == "__main__":
    main()
