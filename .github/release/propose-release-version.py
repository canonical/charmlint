# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Work out which version to release, and write its changelog entry.

Called by the propose-release workflow, from a checkout of `main`. Everything
it needs comes from the environment the workflow sets:

    VERSION_INPUT  An explicit version, or empty to infer one from the commits.
    DRY_RUN        'true' when nothing is going to be pushed.
    CHANGELOG      The uvx `--from` spec for the team's changelog tool.

It writes the changelog entry for the commits since the last tag to
`$RUNNER_TEMP/changes-entry.md`, for the later steps, and any fixes to
charmlint itself to `$RUNNER_TEMP/behaviour-fixes.md` and any changes left out
of the entry to `$RUNNER_TEMP/left-out.md`, for the pull request's description
and the run summary. It sets `previous` (the last tag, with its `v`) and `version`
(without one) as step outputs. Every refusal is a workflow error
annotation and a non-zero exit.
"""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys
import typing

# A feature that names a rule by its ID, such as "add JUJU-001", is listed under
# this heading rather than with the other features.
RULES_HEADING = "New and changed rules"
RULE_ID = r"\b[A-Z]+-\d{3}\b"

# What `changes-entry` prints to stderr in front of the title of a change that
# has `Changelog: none` in its description.
LEFT_OUT = "changelog: left out, as its description asks: "


def run(*args: str, input: str | None = None) -> str:
    """Run a command and return its stdout, leaving stderr to reach the log."""
    return subprocess.run(args, input=input, stdout=subprocess.PIPE, text=True, check=True).stdout


def succeeds(*args: str) -> bool:
    """Run a command quietly and say whether it exited zero."""
    return subprocess.run(args, capture_output=True).returncode == 0


def fail(message: str) -> typing.NoReturn:
    """Report an error annotation on the workflow run, and stop."""
    print(f"::error::{message}")
    sys.exit(1)


def behaviour_fixes(previous: str) -> str:
    """The fixes since `previous` that change charmlint itself, as a Markdown list.

    In docs/explanation/versioning.md, a fix that makes a rule report more, or
    that changes the CLI or configuration in a breaking way, is a minor
    release, and the commits can't say whether one does. These are the ones
    for a person to check. A fix outside `src/charmlint`, such as one to CI,
    rarely changes what charmlint does, so it isn't listed.
    """
    subjects = run(
        "git", "log", "--reverse", "--no-merges", "--format=%s", f"{previous}..HEAD",
        "--", "src/charmlint",
    ).splitlines()  # fmt: skip
    fixes = [subject for subject in subjects if re.match(r"fix(\([^()]*\))?: ", subject)]
    return "".join(f"* {subject}\n" for subject in fixes)


def left_out(stderr: str) -> str:
    """The changes that `changes-entry` says it left out, as a Markdown list."""
    subjects = [
        line.removeprefix(LEFT_OUT) for line in stderr.splitlines() if line.startswith(LEFT_OUT)
    ]
    return "".join(f"* {subject}\n" for subject in subjects)


def main() -> None:
    """Pick the version, check it can be released, and write its entry."""
    version_input = os.environ["VERSION_INPUT"].removeprefix("v")
    dry_run = os.environ["DRY_RUN"] == "true"
    changelog = os.environ["CHANGELOG"]
    repository = os.environ["GITHUB_REPOSITORY"]
    runner_temp = pathlib.Path(os.environ["RUNNER_TEMP"])
    tool = ("uvx", "--from", changelog, "changelog")

    # The last tag, rather than the version in pyproject.toml, so that the
    # changelog range and the version it is counted from cannot drift apart.
    # Tags have a `v` in front; the changelog tool wants bare versions.
    try:
        previous = run(
            "git", "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*.[0-9]*.[0-9]*", "HEAD"
        ).strip()
    except subprocess.CalledProcessError:
        fail("No release tag in the history of main to count from.")
    print(f"Last tag on main: {previous}")

    log_format = run(*tool, "git-log-format").strip()
    log = run(
        "git", "log", "--reverse", "--no-merges", f"--format={log_format}", f"{previous}..HEAD"
    )

    fixes_to_check = ""
    if version_input:
        # An explicit version is used as it stands, with no inference.
        version = version_input
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+((a|b|rc)[0-9]+)?", version):
            fail(f"'{version}' is not X.Y.Z or X.Y.Z{{a,b,rc}}N.")
    else:
        # `next-version` refuses to count from a pre-release such as 0.4.0rc1,
        # since only a person knows whether the next one is rc2 or final.
        try:
            output = run(
                *tool, "next-version", "--previous", previous.removeprefix("v"), input=log
            )
        except subprocess.CalledProcessError:
            fail(
                f"Could not work out the version after {previous}."
                " Run this again with an explicit version."
            )
        try:
            fields = dict(line.split("=", 1) for line in output.splitlines())
            version, size = fields["version"], fields["size"]
        except (ValueError, KeyError):
            fail(f"next-version printed something other than version= and size=: {output!r}")
        print(f"The commits since {previous} are a {size} release.")
        # A minor release is already the bigger bump, so there's nothing to check.
        if size == "patch":
            fixes_to_check = behaviour_fixes(previous)
    (runner_temp / "behaviour-fixes.md").write_text(fixes_to_check)

    if succeeds("git", "rev-parse", "-q", "--verify", f"refs/tags/v{version}"):
        fail(f"v{version} is already tagged.")

    # Checked here rather than at the push, so that a leftover branch costs
    # nothing: everything after this check writes files and spends a model
    # call. A dry run never pushes, so a leftover branch doesn't block one.
    if not dry_run and succeeds(
        "gh", "api", f"repos/{repository}/git/ref/heads/release-prep-{version}"
    ):
        fail(
            f"A release-prep-{version} branch already exists. Delete it, or finish the pull request that goes with it, before proposing {version} again."
        )

    result = subprocess.run(
        [
            *tool,
            "changes-entry",
            "--repo",
            repository,
            "--tag",
            version,
            "--feature-section",
            RULES_HEADING,
            RULE_ID,
        ],
        input=log,
        capture_output=True,
        text=True,
    )
    # Still in the log, and before the check, so that it says why this failed.
    print(result.stderr, end="", file=sys.stderr)
    result.check_returncode()
    entry = result.stdout
    (runner_temp / "changes-entry.md").write_text(entry)
    (runner_temp / "left-out.md").write_text(left_out(result.stderr))
    print(entry, end="")

    count = run("git", "rev-list", "--count", f"{previous}..HEAD").strip()
    print(f"Releasing {version}, from the {count} commits since {previous}.")
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        f.write(f"previous={previous}\nversion={version}\n")


if __name__ == "__main__":
    main()
