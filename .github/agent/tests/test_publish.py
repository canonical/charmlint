"""The publish job's checks on what the agent produced."""

from __future__ import annotations

import argparse
import json
import pathlib
import subprocess

import publish
import pytest
import trigger

# ---- clean_text ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a <b>bold</b> & more", "a &lt;b>bold&lt;/b> &amp; more"),
        ("thanks @someone", "thanks @\u200bsomeone"),
        ("_@someone_", "_@\u200bsomeone_"),
        ("@canonical/charm-tech", "@\u200bcanonical/charm-tech"),
        ("Fixes #12", "#12"),
        ("closes: canonical/charmlint#3", "canonical/charmlint#3"),
        ("ghp_" + "a" * 36, "(removed)"),
        ("sk-or-v1-" + "0" * 40, "(removed)"),
        ("hid​den\U000e0041 text", "hidden text"),
        ("Fi⁠xes #12", "#12"),
        ("ghp_​" + "a" * 36, "(removed)"),
    ],
)
def test_clean_text_prose(text: str, expected: str) -> None:
    assert publish.clean_text(text) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/canonical/charmlint/pull/1",
        "https://canonical.com/juju/docs/juju-cli/latest/reference/hook/#install",
        "https://charmhub.io/postgresql",
    ],
)
def test_clean_text_keeps_allowed_links(url: str) -> None:
    assert publish.clean_text(f"see {url} now") == f"see {url} now"


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/x",
        "http://github.com/canonical/charmlint",
        "https://github.com/someone-else/repo",
        "https:evil.example",
        "https:\\\\evil.example",
        "https://ubuntu.com/../x",
        "https://ubuntu.com/%2e%2e/x",
        "//evil.example/x",
        "\\/\\/evil.example/x",
        "/\\evil.example/x",
        "https\\://evil.example/x",
        "www.evil.example",
    ],
)
def test_clean_text_removes_other_links(url: str) -> None:
    assert publish.clean_text(f"see {url} now") == "see (link removed) now"


@pytest.mark.parametrize(
    "text",
    [
        # Each of these is rendered as live HTML by GitHub, though a simple
        # model of code spans and fences would call it code.
        "\\`<a href=x>click</a>\\`",
        "``<img src=x>`",
        "`x\n# <img src=x>\n`",
        "```x`\n<img src=x>\n",
        "`x\n\n<img src=x>\n\ny`",
        # And code really is code, but is escaped too: there is no telling.
        "a `<b>` b\n\n```\n<img src=x>\n```\n",
    ],
)
def test_clean_text_escapes_html_everywhere(text: str) -> None:
    assert "<" not in publish.clean_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "```x`\nsee https://evil.example and @someone\n",
        "Use ` to quote and ping @someone",
        "`@someone`",
    ],
)
def test_clean_text_removes_links_and_mentions_everywhere(text: str) -> None:
    cleaned = publish.clean_text(text)
    assert "evil.example" not in cleaned
    assert "@someone" not in cleaned


def test_clean_text_plain_text_is_not_escaped() -> None:
    assert publish.clean_text("a < b & c", markdown=False) == "a < b & c"


# ---- fences ---------------------------------------------------------------------


@pytest.mark.parametrize("text", ["plain", "```\nx\n```", "`````\ny\n`````", "````"])
def test_fenced_cannot_be_closed_from_inside(text: str) -> None:
    out = publish.fenced(text)
    fence = out.splitlines()[0]
    assert set(fence) == {"`"}
    assert out == f"{fence}\n{text}\n{fence}"
    assert all(not line.startswith(fence) for line in text.splitlines())


def test_plan_round_trips_through_the_issue_comment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(trigger, "edits_allowed", lambda c: True)
    plan = "# Plan\n\n````python\nx = 1\n````\n\n```\ny\n```\n\nVerdict: PROCEED"
    (tmp_path / "plan.md").write_text(plan)
    body = publish.plan_comment(tmp_path, "intro")
    # A maintainer's edit in the browser comes back with CRLF line endings.
    comments = [{"user": {"login": trigger.BOT}, "body": body.replace("\n", "\r\n")}]
    assert trigger.find_plan(comments, tmp_path)
    assert (tmp_path / "plan.md").read_text() == plan + "\n"


def test_long_plan_is_truncated_visibly_and_still_round_trips(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(trigger, "edits_allowed", lambda c: True)
    (tmp_path / "plan.md").write_text("# Plan\n\n" + "word " * 20_000)
    body = publish.plan_comment(tmp_path, "intro", built=True)
    assert len(body) <= publish.MAX_BODY
    comments = [{"user": {"login": trigger.BOT}, "body": body}]
    assert trigger.find_plan(comments, tmp_path, revising=True)
    assert (tmp_path / "plan.md").read_text().endswith("(plan truncated)\n")


# ---- pr_title -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("feat: add FOO-001 (foo)", "feat: add FOO-001 (foo)"),
        ("fix!: stop reporting bar", "fix: stop reporting bar"),
        ("add a rule", "feat: add a rule"),
        ("feat(rules): scoped", "feat: feat(rules): scoped"),
        ("", "feat: new rule"),
        ("feat: <b>x</b> @y", "feat: bx/b y"),
    ],
)
def test_pr_title(tmp_path: pathlib.Path, title: str, expected: str) -> None:
    (tmp_path / "title.txt").write_text(title + "\n")
    assert publish.pr_title(tmp_path) == expected


# ---- check_tree -----------------------------------------------------------------


def git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def repo(tmp_path: pathlib.Path) -> tuple[pathlib.Path, str]:
    git(tmp_path, "init", "-q")
    rules = tmp_path / "src/charmlint/_rules"
    rules.mkdir(parents=True)
    (rules / "existing.py").write_text("import re\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_old.py").write_text("import subprocess\n")
    (tmp_path / "README.md").write_text("hi\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "start")
    return tmp_path, git(tmp_path, "rev-parse", "HEAD").strip()


def staged_problems(repo: tuple[pathlib.Path, str]) -> list[str]:
    path, start = repo
    git(path, "add", "-A")
    return publish.check_tree(path, start)


def test_check_tree_accepts_a_rule_and_its_test(repo: tuple[pathlib.Path, str]) -> None:
    path, _ = repo
    (path / "src/charmlint/_rules/new.py").write_text("import ast\nimport yaml\n")
    (path / "tests/test_new.py").write_text("import pathlib\n")
    (path / "tests/test_old.py").write_text("import subprocess\n\nX = 1\n")
    assert staged_problems(repo) == []


def test_check_tree_rejects_paths_off_the_allowlist(repo: tuple[pathlib.Path, str]) -> None:
    path, _ = repo
    (path / "README.md").write_text("changed\n")
    (path / "RULES_TRACKER.md").write_text("new\n")
    problems = staged_problems(repo)
    assert any(p.startswith("README.md:") for p in problems)
    assert any(p.startswith("RULES_TRACKER.md:") for p in problems)


def test_check_tree_rejects_deletions(repo: tuple[pathlib.Path, str]) -> None:
    path, _ = repo
    (path / "tests/test_old.py").unlink()
    (path / "src/charmlint/_rules/existing.py").unlink()
    problems = staged_problems(repo)
    assert "tests/test_old.py: deleting a file isn't allowed" in problems
    assert "src/charmlint/_rules/existing.py: deleting a file isn't allowed" in problems


def test_check_tree_rejects_symlinks_and_executables(repo: tuple[pathlib.Path, str]) -> None:
    path, _ = repo
    (path / "tests/link").symlink_to("/etc/passwd")
    script = path / "tests/run.sh"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    problems = staged_problems(repo)
    assert any("tests/link: mode" in p for p in problems)
    assert any("tests/run.sh: mode" in p for p in problems)


def test_check_tree_rejects_new_imports(repo: tuple[pathlib.Path, str]) -> None:
    path, _ = repo
    (path / "src/charmlint/_rules/existing.py").write_text("import re\nimport os\n")
    (path / "tests/test_new.py").write_text("from subprocess import run\n")
    problems = staged_problems(repo)
    assert any("existing.py:2: `import os` isn't allowed in rule code" in p for p in problems)
    assert any(
        "test_new.py:1: `from subprocess import run` isn't allowed in tests" in p for p in problems
    )


def test_check_tree_rejects_source_that_does_not_parse(repo: tuple[pathlib.Path, str]) -> None:
    path, _ = repo
    (path / "src/charmlint/_rules/new.py").write_text("import subprocess\ndef (:\n")
    problems = staged_problems(repo)
    assert any("doesn't parse" in p for p in problems)


def test_pr_body_says_when_a_review_produced_nothing(tmp_path: pathlib.Path) -> None:
    (tmp_path / "pr.md").write_text("Adds a rule.\n")
    assert "Not fully reviewed" not in publish.pr_body(tmp_path, {}, 12)
    assert "Not fully reviewed" in publish.pr_body(tmp_path, {"unreviewed": ["correctness"]}, 12)


def test_check_tree_does_not_follow_a_symlink(repo: tuple[pathlib.Path, str]) -> None:
    path, _ = repo
    link = path / "tests/test_link.py"
    link.symlink_to("/dev/zero")
    problems = staged_problems(repo)
    assert any("test_link.py: mode" in p for p in problems)


def test_check_tree_does_not_echo_a_path_with_a_newline(repo: tuple[pathlib.Path, str]) -> None:
    path, _ = repo
    (path / "tests/test_x\n<!-- charmlint-agent:plan -->.py").write_text("x = 1\n")
    problems = staged_problems(repo)
    assert problems == [problems[0]]
    assert "\n" not in problems[0]
    assert "control characters" in problems[0]


def test_the_plan_a_pr_was_built_from_is_only_reused_by_a_revision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(trigger, "edits_allowed", lambda c: True)
    (tmp_path / "plan.md").write_text("## Verdict\nPROCEED\n")
    body = publish.plan_comment(tmp_path, "intro", built=True)
    comments = [{"user": {"login": trigger.BOT}, "body": body}]
    (tmp_path / "plan.md").unlink()
    assert not trigger.find_plan(comments, tmp_path)
    assert trigger.find_plan(comments, tmp_path, revising=True)


def test_a_revision_uses_the_built_plan_not_a_later_plan_only_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(trigger, "edits_allowed", lambda c: True)
    (tmp_path / "plan.md").write_text("## Verdict\nPROCEED\nbuilt\n")
    built = publish.plan_comment(tmp_path, "intro", built=True)
    (tmp_path / "plan.md").write_text("## Verdict\nPROCEED\nlater\n")
    later = publish.plan_comment(tmp_path, "intro")
    comments = [{"user": {"login": trigger.BOT}, "body": b} for b in (built, later)]
    (tmp_path / "plan.md").unlink()
    assert trigger.find_plan(comments, tmp_path, revising=True)
    assert "built" in (tmp_path / "plan.md").read_text()


@pytest.mark.parametrize("url", ["http://[::1]:8080/x", "https://[host]/path", "https://[::1"])
def test_clean_text_removes_a_link_urlsplit_cannot_read(url: str) -> None:
    assert publish.clean_text(f"see {url} for more").startswith("see (link removed)")


def test_an_outcome_the_mode_cannot_produce_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    (tmp_path / "meta.json").write_text('{"outcome": "revision"}')
    failed = []
    monkeypatch.setattr(publish, "fail", lambda *a, **k: failed.append((a, k)))
    args = argparse.Namespace(agent=tmp_path, agent_result="success")
    publish.publish(args, {"issue": 1, "mode": "full"})
    assert failed == [((1, "`revision`."), {"issue": True})]


OLD_REPORT = """\
662 charms scanned (1 `FATAL`, pre-existing), 36 with findings, 36 findings, all warning.

| Rule | TP | Expected to suppress | FP | UNK | Total |
|---|---|---|---|---|---|
| FEATURES-009 | 36 | 0 | 0 | 0 | 36 |

**Totals: 36 findings, 0 FP (0%).**"""
BEFORE_REPORT = "Maintainer edit for @reviewer.\n\n| Key | Value |\n|---|---|\n| a | b |\n\n"
AFTER_REPORT = (
    "\n\n<details><summary>Agent run</summary>\n\n| Stage | Model | Cost |\n"
    "|---|---|---|\n| review | model | $1 |\n\n</details>\n\n"
    "Fixes #323\n\n[Maintainer link](https://example.com/notes)\n"
)


type Revision = tuple[argparse.Namespace, dict, list[tuple[str, ...]], dict[str, str]]


@pytest.fixture
def revision(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> Revision:
    (tmp_path / "meta.json").write_text(
        json.dumps({
            "outcome": "revision",
            "labels": {"TP": 81},
            "blocking": [{"problem": "Every hit was spurious."}],
        })
    )
    (tmp_path / "findings.summary.json").write_text('{"charms": 662, "fatal": 1}')
    rows = [
        {
            "rule_id": "FEATURES-009",
            "label": "TP",
            "change": "added",
            "severity": "warning",
            "charm": f"charm-{i}",
        }
        for i in range(81)
    ]
    (tmp_path / "classified.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    (tmp_path / "publish.diff").write_text("")
    (tmp_path / "counts.md").write_text(OLD_REPORT)  # The publish job uses classification.
    (tmp_path / "revision-comment.md").write_text(
        "| Rule | TP | FP |\n|---|---|---|\n| FEATURES-009 | 79 | 2 |\n\n"
        "Every alert was a false alarm.\n"
        "I kept the guard for Juju 3.5.\n\n"
        "Still open: check the alias in \x60src/a.py:32\x60.\n"
    )
    args = argparse.Namespace(agent=tmp_path, agent_result="success", repo_dir=tmp_path)
    trig = {"issue": 323, "mode": "revise", "pr": 534}
    calls = []
    state = {"body": BEFORE_REPORT + OLD_REPORT + AFTER_REPORT}

    def api(*args: str, stdin: str | None = None) -> dict | None:
        calls.append(args)
        if args[0] == "-X":
            assert args[:2] == ("-X", "PATCH")
            assert args[3:] == ("--input", "-")
            assert stdin is not None
            payload = json.loads(stdin)
            assert set(payload) == {"body"}
            state["body"] = payload["body"]
            return None
        if args[0].endswith("/pulls/534"):
            return state.copy()
        assert args[0].endswith("/issues/534/comments")
        return None

    def push(*args: object) -> bool:
        calls.append(("push",))
        return True

    monkeypatch.setattr(publish, "gh", api)
    monkeypatch.setattr(publish, "apply", push)
    return args, trig, calls, state


def test_revision_uses_the_same_report_for_the_pr_and_comment(revision: Revision) -> None:
    args, trig, calls, state = revision
    assert publish.publish(args, trig) == 0
    assert [c[0].rsplit("/", 1)[-1] for c in calls] == ["534", "push", "534", "-X", "comments"]
    body = state["body"]
    report = body.removeprefix(BEFORE_REPORT).removesuffix(AFTER_REPORT)
    assert body == BEFORE_REPORT + report + AFTER_REPORT
    assert "| FEATURES-009 | 81 | 0 | 0 | 0 | 81 |" in report
    assert "**Totals: 81 findings, 0 FP (0%).**" in report
    assert OLD_REPORT not in body
    reply = calls[-1][-1].removeprefix("body=")
    assert reply.startswith(trigger.REVISION_MARKER)
    assert reply.count(report) == 1
    assert "79 | 2" not in reply
    assert "Every alert was a false alarm." not in reply
    assert "Every hit was spurious." not in reply
    assert "`revision-comment.md` in the run's `agent-out` artifact" in reply
    assert "There are open review or evaluation points" in reply
    assert "Run log and stage outputs" in reply
    replies = (args.agent / "revision-comment.md").read_text()
    assert "I kept the guard for Juju 3.5." in replies
    assert "Still open: check the alias" in replies

    calls.clear()
    publish.publish(args, trig)
    assert state["body"] == body
    assert not any(c[0] == "-X" for c in calls)
    assert state["body"].count(publish.CORPUS_TABLE_HEADER) == 1


def test_revision_accepts_an_empty_classification(revision: Revision) -> None:
    args, trig, calls, state = revision
    (args.agent / "meta.json").write_text('{"outcome": "revision", "labels": {}}')
    (args.agent / "classified.jsonl").write_text("")
    publish.publish(args, trig)
    report = "**Totals: 0 findings, 0 FP (0%).**"
    assert report in state["body"]
    assert report in calls[-1][-1]
    assert "| FEATURES-009 |" not in state["body"]

    calls.clear()
    publish.publish(args, trig)  # The table with no rule rows is also replaceable.
    assert not any(c[0] == "-X" for c in calls)


def test_revision_includes_body_edits_made_while_pushing(
    revision: Revision, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, trig, calls, state = revision

    # This is within GitHub's text limit but too large for one Linux argv entry.
    maintainer_edit = "\nA late maintainer edit.\n" + "\U0001f4dd" * 36_000 + "\n"

    def edit_during_push(*args: object) -> bool:
        state["body"] = (state["body"] + maintainer_edit).replace("\n", "\r\n")
        return False

    monkeypatch.setattr(publish, "apply", edit_during_push)
    publish.publish(args, trig)
    assert state["body"].startswith(BEFORE_REPORT.replace("\n", "\r\n"))
    assert state["body"].endswith((AFTER_REPORT + maintainer_edit).replace("\n", "\r\n"))
    assert "\r\n| FEATURES-009 | 81 | 0 | 0 | 0 | 81 |\r\n" in state["body"]
    assert "\n\nNo code changed in this revision." in calls[-1][-1]


@pytest.mark.parametrize(
    "body",
    [
        "",
        BEFORE_REPORT + AFTER_REPORT,
        OLD_REPORT.replace("**Totals:", "**Numbers:"),
        OLD_REPORT + "\n\n" + OLD_REPORT,
        OLD_REPORT + "\n\n" + OLD_REPORT.replace("**Totals:", "**Numbers:"),
        "~~~markdown\n\n" + OLD_REPORT + "\n~~~",
        "<!--\n\n" + OLD_REPORT + "\n-->",
        "<textarea>\n\n" + OLD_REPORT + "\n</textarea>",
    ],
)
def test_revision_refuses_to_replace_an_unrecognized_body(revision: Revision, body: str) -> None:
    args, trig, calls, state = revision
    state["body"] = body
    with pytest.raises(RuntimeError, match="no single recognizable corpus report"):
        publish.publish(args, trig)
    assert len(calls) == 1
    assert state["body"] == body


def test_revision_refuses_an_oversize_body_before_pushing(revision: Revision) -> None:
    args, trig, calls, state = revision
    state["body"] += "\n\n" + "x" * publish.MAX_BODY
    with pytest.raises(RuntimeError, match="updated PR body exceeds the publication size limit"):
        publish.publish(args, trig)
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("artifact", "replacement"),
    [
        ("classified.jsonl", None),
        ("classified.jsonl", ""),
        ("classified.jsonl", "invalid json"),
        ("classified.jsonl", '{"rule_id": "| @mention |"}\n'),
        ("findings.summary.json", None),
        ("findings.summary.json", '{"charms": "662", "fatal": 1}'),
    ],
)
def test_revision_refuses_invalid_classification(
    revision: Revision, artifact: str, replacement: str | None
) -> None:
    args, trig, calls, _ = revision
    path = args.agent / artifact
    if replacement is None:
        path.unlink()
    else:
        path.write_text(replacement)
    with pytest.raises(
        RuntimeError, match=r"revision corpus|classified revision|classified findings"
    ):
        publish.publish(args, trig)
    assert not calls


def test_failed_revision_keeps_the_body_even_with_success_metadata(revision: Revision) -> None:
    args, trig, calls, state = revision
    args.agent_result = "failure"
    publish.publish(args, trig)
    assert len(calls) == 1
    assert "the agent job didn't finish" in calls[0][-1]
    assert trigger.REVISION_MARKER not in calls[0][-1]
    assert state["body"] == BEFORE_REPORT + OLD_REPORT + AFTER_REPORT


def test_rejected_patch_leaves_the_pr_body_and_revision_marker_alone(
    revision: Revision, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, trig, calls, state = revision

    def reject(*args: object) -> bool:
        raise RuntimeError("the change failed the publish checks")

    monkeypatch.setattr(publish, "apply", reject)
    with pytest.raises(RuntimeError, match="failed the publish checks"):
        publish.publish(args, trig)
    assert len(calls) == 1
    assert state["body"] == BEFORE_REPORT + OLD_REPORT + AFTER_REPORT


@pytest.mark.parametrize("malformed_response", [False, True])
def test_revision_marks_the_review_addressed_if_body_edit_fails_after_push(
    revision: Revision, monkeypatch: pytest.MonkeyPatch, malformed_response: bool
) -> None:
    args, trig, calls, state = revision
    api = publish.gh

    def fail_edit(*args: str, stdin: str | None = None) -> dict | None:
        if args[0] == "-X":
            raise subprocess.CalledProcessError(1, "gh", stderr="PATCH failed")
        if malformed_response and args[0].endswith("/pulls/534") and ("push",) in calls:
            return None
        return api(*args, stdin=stdin)

    monkeypatch.setattr(publish, "gh", fail_edit)
    assert publish.publish(args, trig) == 1
    assert sum(c[0].endswith("/comments") for c in calls) == 1
    assert ("push",) in calls
    assert state["body"] == BEFORE_REPORT + OLD_REPORT + AFTER_REPORT
    reply = calls[-1][-1].removeprefix("body=")
    assert reply.startswith(trigger.REVISION_MARKER)
    assert "The PR body could not be updated." in reply
    assert "**Totals: 81 findings, 0 FP (0%).**" in reply


@pytest.mark.parametrize("patch", ["", "not applied\n"])
def test_a_branch_that_moved_during_the_run_is_refused(tmp_path: pathlib.Path, patch: str) -> None:
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(repo))
    git(repo, "checkout", "-qb", "main")
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "start")
    start = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-qb", "agent/issue-1")
    (repo / "a.txt").write_text("b\n")
    git(repo, "commit", "-qam", "someone pushed")
    git(repo, "push", "-q", "origin", "agent/issue-1")
    agent = tmp_path / "agent"
    agent.mkdir()
    (agent / "publish.diff").write_text(patch)
    trig = {"start_sha": start, "branch": "agent/issue-1", "mode": "revise"}
    with pytest.raises(RuntimeError, match="the branch moved"):
        publish.apply(repo, agent, trig, "msg")


def moved_default(tmp_path: pathlib.Path, later: str) -> tuple[pathlib.Path, pathlib.Path, str]:
    """An origin whose main moved on (writing to LATER) after the run's start commit."""
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(repo))
    git(repo, "checkout", "-qb", "main")
    (repo / "tests").mkdir()
    (repo / "tests/test_b.py").write_text("B = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "start")
    start = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "push", "-q", "origin", "main")
    (repo / later).write_text("moved\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "main moved on")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", start)
    agent = tmp_path / "agent"
    agent.mkdir()
    return repo, agent, start


def test_a_new_branch_is_built_on_the_default_branch_as_it_is_now(tmp_path: pathlib.Path) -> None:
    repo, agent, start = moved_default(tmp_path, "c.txt")
    (agent / "publish.diff").write_text(
        "--- /dev/null\n+++ b/tests/test_new.py\n@@ -0,0 +1 @@\n+X = 1\n"
    )
    trig = {"start_sha": start, "branch": "agent/issue-1", "mode": "full"}
    assert publish.apply(repo, agent, trig, "feat: x")
    main = git(repo, "rev-parse", "origin/main").strip()
    pushed = git(repo, "rev-parse", "origin/agent/issue-1^").strip()
    assert pushed == main
    assert git(repo, "show", "origin/agent/issue-1:c.txt") == "moved\n"


def test_a_new_branch_that_conflicts_with_the_moved_default_is_refused(
    tmp_path: pathlib.Path,
) -> None:
    repo, agent, start = moved_default(tmp_path, "tests/test_b.py")
    (agent / "publish.diff").write_text(
        "--- a/tests/test_b.py\n+++ b/tests/test_b.py\n@@ -1 +1 @@\n-B = 1\n+B = 2\n"
    )
    trig = {"start_sha": start, "branch": "agent/issue-1", "mode": "full"}
    with pytest.raises(RuntimeError, match="conflicts with main"):
        publish.apply(repo, agent, trig, "feat: x")
