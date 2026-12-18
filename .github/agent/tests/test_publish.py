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


def test_pr_body_inserts_the_report_between_trusted_markers(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    meta = write_corpus(tmp_path, 1)
    meta["unreviewed"] = ["correctness"]
    (tmp_path / "pr.md").write_text(
        f"Adds a rule.\n\n{publish.CORPUS_START}\n{publish.CORPUS_END}\n\n" + "long text " * 100
    )
    monkeypatch.setattr(publish, "MAX_BODY", 900)
    body = publish.pr_body(tmp_path, meta, 12)
    narrative, block = body.split(publish.CORPUS_START)
    report, closing = block.split(publish.CORPUS_END)
    assert narrative.startswith("Adds a rule.")
    assert narrative.count("&lt;!-- charmlint-agent:corpus-") == 2
    assert report.count("**Totals: 1 findings, 0 FP (0%).**") == 1
    assert "Not fully reviewed" in closing
    assert "Run log and stage outputs" in closing
    assert closing.endswith("Fixes #12\n")
    assert len(body) <= publish.MAX_BODY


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
BEFORE_REPORT = (
    "`````example````` and `<!--` in a code span. @reviewer\n\n"
    "<!-- Maintainer note -->\n\n| Key | Value |\n|---|---|\n| a | b |\n\n"
)
AFTER_REPORT = "\n\n<details>Footer</details>\n\nFixes #323\n\n[Link](https://example.com/notes)\n"
MARKED_PR = (
    f"{BEFORE_REPORT}{publish.CORPUS_START}\n{OLD_REPORT}\n{publish.CORPUS_END}{AFTER_REPORT}"
)
TOTALS = "**Totals: 81 findings, 0 FP (0%).**"


def write_corpus(agent: pathlib.Path, count: int = 81) -> dict:
    (agent / "findings.summary.json").write_text('{"charms": 662, "fatal": 1}')
    rows = [
        {
            "rule_id": "FEATURES-009",
            "label": "TP",
            "change": "added",
            "severity": "warning",
            "charm": f"charm-{i}",
        }
        for i in range(count)
    ]
    (agent / "classified.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    return {"labels": {"TP": count} if count else {}}


type Revision = tuple[argparse.Namespace, dict, list[str], dict[str, str | None]]


@pytest.fixture
def revision(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> Revision:
    meta = write_corpus(tmp_path)
    (tmp_path / "meta.json").write_text(json.dumps({"outcome": "revision", **meta}))
    (tmp_path / "publish.diff").write_text("")
    (tmp_path / "counts.md").write_text(OLD_REPORT)  # The publisher renders from classification.
    (tmp_path / "revision-comment.md").write_text(
        "Yes, the guard still supports Juju 3.5. I kept the fallback for @reviewer.\n"
        "See <notes> at https://evil.example and Fixes #99.\n\n"
        "Still open:\n\n"
        "- The guard may miss a type alias.\n"
        "- Possible miss, not flagged: charm/src/a.py:32: uses an alias.\n"
        "- Deferred by the plan, not flagged: charm/src/b.py:7: a separate rule.\n"
        "- Not reviewed for correctness: the reviewer produced no readable output.\n"
        "- charmlint crashes on broken-charm: could not parse YAML.\n"
        "- The run stopped before the last review fix was re-reviewed.\n"
    )
    args = argparse.Namespace(agent=tmp_path, agent_result="success", repo_dir=tmp_path)
    trig = {"issue": 323, "mode": "revise", "pr": 534}
    calls = []
    state: dict[str, str | None] = {"body": MARKED_PR}

    def api(*args: str, stdin: str | None = None) -> dict | None:
        if args[0].endswith("/issues/534/comments"):
            calls.append("comment")
            assert args[1:] == ("-X", "POST", "--input", "-")
            assert stdin is not None
            state["reply"] = json.loads(stdin)["body"]
        elif args[:2] == ("-X", "PATCH"):
            calls.append("patch")
            assert args[2].endswith("/pulls/534")
            assert args[3:] == ("--input", "-")
            assert stdin is not None
            payload = json.loads(stdin)
            assert set(payload) == {"body"}
            state["body"] = payload["body"]
        else:
            assert args[0].endswith("/pulls/534")
            calls.append("get")
            return {"body": state["body"]}
        return None

    def push(*args: object) -> bool:
        calls.append("apply")
        return True

    monkeypatch.setattr(publish, "gh", api)
    monkeypatch.setattr(publish, "apply", push)
    return args, trig, calls, state


def test_revision_publishes_the_same_report_and_keeps_detailed_review_responses(
    revision: Revision,
) -> None:
    args, trig, calls, state = revision
    assert publish.publish(args, trig) == 0
    assert calls == ["apply", "get", "patch", "comment"]
    body = state["body"]
    assert body is not None
    before, marked = body.split(publish.CORPUS_START)
    report, after = marked.split(publish.CORPUS_END)
    assert before == BEFORE_REPORT
    assert after == AFTER_REPORT
    assert "| FEATURES-009 | 81 | 0 | 0 | 0 | 81 |" in report
    assert TOTALS in report
    assert OLD_REPORT not in body
    reply = state["reply"]
    assert reply is not None
    assert reply.startswith(trigger.REVISION_MARKER)
    assert reply.count(report.strip()) == 1
    assert "Yes, the guard still supports Juju 3.5." in reply
    assert "@\u200breviewer" in reply
    assert "&lt;notes>" in reply
    assert "evil.example" not in reply
    assert "Fixes #99" not in reply
    assert "Still open:" in reply
    assert "The guard may miss a type alias." in reply
    assert "Possible miss, not flagged: charm/src/a.py:32" in reply
    assert "Deferred by the plan, not flagged: charm/src/b.py:7" in reply
    assert "Not reviewed for correctness" in reply
    assert "charmlint crashes on broken-charm" in reply
    assert "The run stopped before the last review fix was re-reviewed." in reply
    assert "<details><summary>Agent run</summary>" in reply

    calls.clear()
    publish.publish(args, trig)
    assert calls == ["apply", "get", "comment"]
    assert state["body"] == body


def test_revision_replaces_an_edited_report_and_preserves_late_body_edits(
    revision: Revision, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, trig, calls, state = revision
    maintainer_edit = "\nLate edit. Meta: " + "\U0001f4dd" * 36_000 + "\n"

    def edit_during_push(*args: object) -> bool:
        calls.append("apply")
        body = MARKED_PR.replace(OLD_REPORT, "Someone renamed the columns.\n\n| Notes |\n|---|")
        state["body"] = (body + maintainer_edit).replace("\n", "\r\n")
        return True

    monkeypatch.setattr(publish, "apply", edit_during_push)
    assert publish.publish(args, trig) == 0
    body = state["body"]
    assert body is not None
    assert calls == ["apply", "get", "patch", "comment"]
    assert body.startswith((BEFORE_REPORT + publish.CORPUS_START + "\n").replace("\n", "\r\n"))
    assert body.endswith(
        (publish.CORPUS_END + AFTER_REPORT + maintainer_edit).replace("\n", "\r\n")
    )
    assert f"\r\n{TOTALS}\r\n" in body
    assert "Someone renamed the columns." not in body


def test_revision_accepts_empty_classification_and_keeps_the_report_with_long_prose(
    revision: Revision, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, trig, _, state = revision
    (args.agent / "meta.json").write_text(
        json.dumps({"outcome": "revision", **write_corpus(args.agent, 0)})
    )
    (args.agent / "revision-comment.md").write_text("long prose " * 100)
    monkeypatch.setattr(publish, "MAX_BODY", 1200)
    assert publish.publish(args, trig) == 0
    zero = "**Totals: 0 findings, 0 FP (0%).**"
    assert zero in (state["body"] or "")
    reply = state["reply"]
    assert reply is not None
    assert reply.startswith(trigger.REVISION_MARKER)
    assert zero in reply
    assert "Run log and stage outputs" in reply
    assert len(reply) <= publish.MAX_BODY


@pytest.mark.parametrize(
    ("body", "notice"),
    [
        (BEFORE_REPORT + OLD_REPORT + AFTER_REPORT, "it has no corpus report markers"),
        (None, "it has no corpus report markers"),
        (MARKED_PR.replace(publish.CORPUS_END, ""), "markers are incomplete or ambiguous"),
        (
            f"{publish.CORPUS_START}\n{MARKED_PR}",
            "markers are incomplete or ambiguous",
        ),
        (f"{publish.CORPUS_END}\n{publish.CORPUS_START}", "markers are incomplete or ambiguous"),
        (MARKED_PR + "x" * publish.MAX_BODY, "exceeds the publication size limit"),
    ],
)
def test_unusable_pr_body_still_gets_the_revision_and_marked_comment(
    revision: Revision, body: str | None, notice: str
) -> None:
    args, trig, calls, state = revision
    state["body"] = body
    assert publish.publish(args, trig) == 0
    assert calls == ["apply", "get", "comment"]
    assert state["body"] == body
    reply = state["reply"]
    assert reply is not None
    assert reply.startswith(trigger.REVISION_MARKER)
    assert TOTALS in reply
    assert "Still open:" in reply
    assert notice in reply


@pytest.mark.parametrize(
    ("artifact", "replacement", "reason"),
    [
        ("findings.summary.json", None, "artifacts are missing"),
        ("findings.summary.json", '{"charms": "662", "fatal": 1}', "summary is invalid"),
        ("classified.jsonl", "invalid json", "artifacts are missing"),
        ("classified.jsonl", '{"rule_id": "| @mention |"}\n', "finding is invalid"),
        (
            "classified.jsonl",
            '{"rule_id":"FEATURES-009","charm":"c","severity":"info","change":"added","label":"other"}\n',
            "finding is invalid",
        ),
        ("classified.jsonl", "", "do not match"),
    ],
)
def test_revision_refuses_invalid_classification(
    revision: Revision, artifact: str, replacement: str | None, reason: str
) -> None:
    args, trig, calls, _ = revision
    path = args.agent / artifact
    if replacement is None:
        path.unlink()
    else:
        path.write_text(replacement)
    with pytest.raises(RuntimeError, match=reason):
        publish.publish(args, trig)
    assert not calls


@pytest.mark.parametrize("result", ["failure", "cancelled"])
def test_failed_revision_keeps_the_body_even_with_success_metadata(
    revision: Revision, result: str
) -> None:
    args, trig, calls, state = revision
    args.agent_result = result
    publish.publish(args, trig)
    assert calls == ["comment"]
    assert "the agent job didn't finish" in (state["reply"] or "")
    assert trigger.REVISION_MARKER not in (state["reply"] or "")
    assert state["body"] == MARKED_PR


def test_rejected_patch_leaves_the_pr_body_and_revision_marker_alone(
    revision: Revision, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, trig, calls, state = revision

    def reject(*args: object) -> bool:
        raise RuntimeError("the change failed the publish checks")

    monkeypatch.setattr(publish, "apply", reject)
    with pytest.raises(RuntimeError, match="failed the publish checks"):
        publish.publish(args, trig)
    assert not calls
    assert state["body"] == MARKED_PR


@pytest.mark.parametrize("failed_request", ["GET", "PATCH"])
def test_revision_marks_the_review_addressed_if_body_update_fails_after_push(
    revision: Revision, monkeypatch: pytest.MonkeyPatch, failed_request: str
) -> None:
    args, trig, calls, state = revision
    api = publish.gh

    def fail_edit(*args: str, stdin: str | None = None) -> dict | None:
        if args[:2] == ("-X", "PATCH") or (
            failed_request == "GET" and args[0].endswith("/pulls/534")
        ):
            raise subprocess.CalledProcessError(1, "gh", stderr="GitHub API failed")
        return api(*args, stdin=stdin)

    monkeypatch.setattr(publish, "gh", fail_edit)
    assert publish.publish(args, trig) == 1
    assert calls[0] == "apply"
    assert calls.count("comment") == 1
    assert state["body"] == MARKED_PR
    reply = state["reply"]
    assert reply is not None
    assert reply.startswith(trigger.REVISION_MARKER)
    assert "The PR body could not be updated." in reply
    assert TOTALS in reply


REVISION_PATCH = "--- a/tests/test_b.py\n+++ b/tests/test_b.py\n@@ -1 +1 @@\n-B = 1\n+B = 2\n"


@pytest.mark.parametrize(
    ("moved", "patch"), [(False, ""), (True, ""), (False, REVISION_PATCH), (True, REVISION_PATCH)]
)
def test_checks_the_branch_before_publishing_even_without_a_patch(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, moved: bool, patch: str
) -> None:
    repo_dir, agent, start = moved_default(tmp_path, "later.txt")
    branch = "agent/issue-1"
    head = git(repo_dir, "rev-parse", "origin/main").strip() if moved else start
    git(repo_dir, "push", "-q", "origin", f"{head}:refs/heads/{branch}")
    (agent / "publish.diff").write_text(patch)
    (agent / "revision-comment.md").write_text(
        "The <guard> remains in place, @reviewer.\n\nStill open:\n\n"
        "- Blocking finding: an alias is missing.\n"
        "- Possible miss: charm/src/a.py:32.\n"
        "- charmlint crashes on broken-charm.\n"
    )
    (agent / "meta.json").write_text(json.dumps({"outcome": "revision", **write_corpus(agent)}))
    trig = {"issue": 1, "pr": 534, "mode": "revise", "start_sha": start, "branch": branch}
    args = argparse.Namespace(agent=agent, agent_result="success", repo_dir=repo_dir)
    sent = []
    pushes = []
    publish_git = publish.git

    def record_git(repo: pathlib.Path, *args: str) -> str:
        if args[0] == "push":
            pushes.append(args)
        return publish_git(repo, *args)

    def api(*args: str, stdin: str | None = None) -> dict | None:
        if stdin is None:
            return {"body": MARKED_PR}
        sent.append((args[0], json.loads(stdin)["body"]))
        return None

    monkeypatch.setattr(publish, "git", record_git)
    monkeypatch.setattr(publish, "gh", api)
    if moved and patch:
        with pytest.raises(RuntimeError, match="the branch moved"):
            publish.publish(args, trig)
        assert not sent
    else:
        assert publish.publish(args, trig) == 0
        endpoint, reply = sent[-1]
        assert endpoint.endswith("/issues/534/comments")
        assert reply.startswith(trigger.REVISION_MARKER)
        if moved:
            assert len(sent) == 1
            assert (
                "The &lt;guard> remains in place, @\u200breviewer.\n\nStill open:\n\n"
                "- Blocking finding: an alias is missing.\n"
                "- Possible miss: charm/src/a.py:32.\n"
                "- charmlint crashes on broken-charm."
            ) in reply
            assert "branch moved while the agent was working on the revision" in reply
            assert "Corpus results now:" not in reply
            assert "| Rule |" not in reply
            assert "**Totals:" not in reply
        else:
            (_, body), _ = sent
            assert TOTALS in body
            assert TOTALS in reply
        assert ("No code changed in this revision." in reply) == (not patch)

    remote_head = git(repo_dir, "ls-remote", "origin", f"refs/heads/{branch}").split()[0]
    if patch and not moved:
        assert len(pushes) == 1
        assert git(repo_dir, "rev-parse", f"{remote_head}^").strip() == head
        assert git(repo_dir, "show", f"{remote_head}:tests/test_b.py") == "B = 2\n"
    else:
        assert not pushes
        assert remote_head == head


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
