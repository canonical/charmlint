# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Print what the reference documentation says about the rules a release touches.

Called by the propose-release workflow, from the root of the checkout, with the
file of commit messages as its argument. The output goes to the model that
drafts the release notes, which treats it as fact: the commit messages don't
always say what a new rule checks for, and never say what an exit code means.

It prints the exit codes, and then the entry and published address of each rule
that the commit messages name by its ID. A rule they only mention in passing is
included too, which does no harm: the changelog decides what is in the notes.
"""

from __future__ import annotations

import pathlib
import re
import sys

DOCS_URL = "https://canonical.com/juju/docs/charmlint"
REFERENCE = pathlib.Path("docs/reference")

# A rule's heading in the rule reference: its ID, then its name.
RULE_HEADING = re.compile(r"^### (?P<id>[A-Z]+-\d{3}) (?P<name>[a-z0-9-]+)$", re.MULTILINE)


def rule_entries(reference: str) -> dict[str, str]:
    """Return each rule's entry in the rule reference, with its address, by ID."""
    entries: dict[str, str] = {}
    for match in RULE_HEADING.finditer(reference):
        # The entry ends at the next heading, of a rule or of a category.
        body = re.split(r"^#{2,3} ", reference[match.end() :], maxsplit=1, flags=re.MULTILINE)[0]
        rule, name = match["id"], match["name"]
        url = f"{DOCS_URL}/reference/rules/#{rule.lower()}-{name}"
        entries[rule] = f"### {rule} ({name})\n\nPage: {url}\n\n{body.strip()}\n"
    return entries


def main() -> None:
    """Print the exit codes and the entries of the rules the commits name."""
    commits = pathlib.Path(sys.argv[1]).read_text()
    cli = (REFERENCE / "cli.md").read_text()
    entries = rule_entries((REFERENCE / "rules.md").read_text())

    print(f"## Exit codes\n\nPage: {DOCS_URL}/reference/cli/#exit-codes")
    print("\n" + cli.partition("## Exit codes")[2].strip())
    print("\n## Rules\n")
    named = set(re.findall(r"\b[A-Z]+-\d{3}\b", commits))
    for rule, entry in entries.items():
        if rule in named:
            print(entry)


if __name__ == "__main__":
    main()
