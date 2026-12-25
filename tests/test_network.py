"""Tests for the link checker, and for turning the network on and off."""

import collections
import http.server
import json
import pathlib
import threading
from collections.abc import Iterator

import pytest

from charmlint import _linter, _network
from charmlint._cli import main
from charmlint._config import LintConfig
from charmlint._models import CharmContext, Diagnostic, Severity
from charmlint._rules import _base
from tests.conftest import make_full_charm


class _Server:
    """A local site whose replies a test sets by path."""

    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"
        # The replies for each path, in order. The last one repeats.
        self.replies: dict[str, list[tuple[int, str | None]]] = {}
        self.requests: collections.Counter[tuple[str, str]] = collections.Counter()
        self.user_agents: set[str | None] = set()
        # Paths that only answer a GET properly.
        self.no_head: set[str] = set()
        # The status a HEAD of a path gets, whatever a GET gets.
        self.head_status: dict[str, int] = {}
        # Paths where a HEAD gets no answer.
        self.ignores_head: set[str] = set()


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Server]:
    # So that a proxy in the environment isn't asked for a local address.
    monkeypatch.setenv("no_proxy", "127.0.0.1")

    class Handler(http.server.BaseHTTPRequestHandler):
        def _reply(self):
            server.requests[self.command, self.path] += 1
            server.user_agents.add(self.headers.get("User-Agent"))
            if self.command == "HEAD" and self.path in server.ignores_head:
                self.close_connection = True
                return
            replies = server.replies.get(self.path, [(404, None)])
            status, location = replies.pop(0) if len(replies) > 1 else replies[0]
            if self.command == "HEAD" and self.path in server.no_head:
                status, location = 404, None
            if self.command == "HEAD" and self.path in server.head_status:
                status, location = server.head_status[self.path], None
            self.send_response(status)
            if location is not None:
                self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_HEAD = _reply

        def log_message(self, format: str, *args: object):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server = _Server(httpd.server_port)
    thread = threading.Thread(target=httpd.serve_forever)
    thread.start()
    yield server
    httpd.shutdown()
    thread.join()
    httpd.server_close()


@pytest.fixture
def checker() -> _network.LinkChecker:
    return _network.LinkChecker(timeout=5, retry_delays=(0, 0))


def _check(checker: _network.LinkChecker, url: str) -> _network.Link:
    return checker.check([url])[url]


class TestLinkChecker:
    def test_working_link(self, site: _Server, checker: _network.LinkChecker):
        site.replies["/a"] = [(200, None)]
        link = _check(checker, f"{site.base}/a")
        assert link.missing is False
        assert link.moved_to is None
        assert all(agent and agent.startswith("charmlint/") for agent in site.user_agents)

    @pytest.mark.parametrize("status", [404, 410])
    def test_missing_page(self, site: _Server, checker: _network.LinkChecker, status: int):
        site.replies["/a"] = [(status, None)]
        assert _check(checker, f"{site.base}/a").missing is True

    @pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
    def test_other_failures_are_unknown(
        self, site: _Server, checker: _network.LinkChecker, status: int
    ):
        site.replies["/a"] = [(status, None)]
        assert _check(checker, f"{site.base}/a").missing is None

    @pytest.mark.parametrize("status", [301, 308])
    def test_permanent_redirect(self, site: _Server, checker: _network.LinkChecker, status: int):
        site.replies["/a"] = [(status, "/b")]
        site.replies["/b"] = [(200, None)]
        link = _check(checker, f"{site.base}/a")
        assert link.moved_to == f"{site.base}/b"
        assert link.missing is False

    @pytest.mark.parametrize("status", [302, 303, 307])
    def test_temporary_redirect_is_not_a_move(
        self, site: _Server, checker: _network.LinkChecker, status: int
    ):
        site.replies["/a"] = [(status, "/b")]
        site.replies["/b"] = [(200, None)]
        link = _check(checker, f"{site.base}/a")
        assert link.moved_to is None
        assert link.final_url == f"{site.base}/b"

    def test_moved_to_stops_at_a_temporary_redirect(
        self, site: _Server, checker: _network.LinkChecker
    ):
        site.replies["/a"] = [(301, "/b")]
        site.replies["/b"] = [(302, "/c")]
        site.replies["/c"] = [(200, None)]
        link = _check(checker, f"{site.base}/a")
        assert link.moved_to == f"{site.base}/b"
        assert link.final_url == f"{site.base}/c"

    @pytest.mark.parametrize(
        ("location", "expected"),
        [("/b", "/c#install"), ("/b#other", "/c#other")],
    )
    def test_moved_to_keeps_the_fragment(
        self, site: _Server, checker: _network.LinkChecker, location: str, expected: str
    ):
        site.replies["/a"] = [(301, location)]
        site.replies["/b"] = [(301, "/c")]
        site.replies["/c"] = [(200, None)]
        link = _check(checker, f"{site.base}/a#install")
        assert link.moved_to == f"{site.base}{expected}"

    def test_get_after_a_server_error_from_head(
        self, site: _Server, checker: _network.LinkChecker
    ):
        site.replies["/a"] = [(200, None)]
        site.head_status["/a"] = 503
        assert _check(checker, f"{site.base}/a").missing is False
        assert site.requests["GET", "/a"] == 1

    def test_get_after_no_answer_from_head(self, site: _Server, checker: _network.LinkChecker):
        site.replies["/a"] = [(200, None)]
        site.ignores_head.add("/a")
        assert _check(checker, f"{site.base}/a").missing is False
        assert site.requests["HEAD", "/a"] == 1
        assert site.requests["GET", "/a"] == 1

    def test_no_get_after_a_429_from_head(self, site: _Server, checker: _network.LinkChecker):
        site.replies["/a"] = [(200, None)]
        site.head_status["/a"] = 429
        assert _check(checker, f"{site.base}/a").missing is None
        assert site.requests["GET", "/a"] == 0

    def test_moved_to_a_missing_page(self, site: _Server, checker: _network.LinkChecker):
        site.replies["/a"] = [(301, "/gone")]
        link = _check(checker, f"{site.base}/a")
        assert link.moved_to == f"{site.base}/gone"
        assert link.missing is True

    def test_redirect_loop_is_unknown(self, site: _Server, checker: _network.LinkChecker):
        site.replies["/a"] = [(302, "/b")]
        site.replies["/b"] = [(302, "/a")]
        assert _check(checker, f"{site.base}/a").missing is None

    @pytest.mark.parametrize("location", ["/b", "file:///etc/hostname"])
    def test_no_move_without_a_final_answer(
        self, site: _Server, checker: _network.LinkChecker, location: str
    ):
        # A loop between /a and /b, or a move to a URL that isn't requested.
        site.replies["/a"] = [(301, location)]
        site.replies["/b"] = [(301, "/a")]
        link = _check(checker, f"{site.base}/a")
        assert link.moved_to is None
        assert link.missing is None

    def test_redirect_to_another_scheme_is_not_followed(
        self, site: _Server, checker: _network.LinkChecker
    ):
        site.replies["/a"] = [(302, "file:///etc/hostname")]
        assert _check(checker, f"{site.base}/a").missing is None

    def test_server_without_head(self, site: _Server, checker: _network.LinkChecker):
        site.replies["/a"] = [(200, None)]
        site.no_head.add("/a")
        assert _check(checker, f"{site.base}/a").missing is False

    def test_temporary_failure_is_retried(self, site: _Server, checker: _network.LinkChecker):
        # HEAD and then GET fail, and the next attempt goes straight to GET.
        site.replies["/a"] = [(503, None), (503, None), (200, None)]
        assert _check(checker, f"{site.base}/a").missing is False
        assert site.requests["HEAD", "/a"] == 1
        assert site.requests["GET", "/a"] == 2

    def test_dead_link_is_only_tried_once_with_head(
        self, site: _Server, checker: _network.LinkChecker
    ):
        site.replies["/a"] = [(503, None)]
        assert _check(checker, f"{site.base}/a").missing is None
        assert site.requests["HEAD", "/a"] == 1
        # One straight after the HEAD, and one for each retry.
        assert site.requests["GET", "/a"] == 3

    def test_each_url_is_requested_once(self, site: _Server, checker: _network.LinkChecker):
        site.replies["/a"] = [(301, "/c")]
        site.replies["/b"] = [(301, "/c")]
        site.replies["/c"] = [(200, None)]
        checker.check([f"{site.base}/a", f"{site.base}/a#part", f"{site.base}/b"])
        checker.check([f"{site.base}/c"])
        assert set(site.requests.values()) == {1}

    @pytest.mark.parametrize(
        "url",
        ["ftp://example.com/", "file:///etc/hostname", "http://127.0.0.1:bad/", "http://[", "x"],
    )
    def test_unusable_url_is_unknown(self, checker: _network.LinkChecker, url: str):
        assert _check(checker, url).missing is None

    def test_connection_refused_is_unknown(self, checker: _network.LinkChecker):
        assert _check(checker, "http://127.0.0.1:1/").missing is None


@pytest.fixture
def network_rule(monkeypatch: pytest.MonkeyPatch) -> str:
    """Register a rule that needs the network, for one test, and return its ID."""
    monkeypatch.setattr(_base, "_RULES", dict(_base._RULES))

    class NeedsNetwork(_base.Rule):
        category = "DOCUMENTATION"
        number = 999
        name = "needs-network-for-tests"
        description = "Always reports a finding"
        default_severity = Severity.INFO
        needs_network = True

        def check(self, context: CharmContext) -> list[Diagnostic]:
            assert isinstance(context.links, _network.LinkChecker)
            return [self.diagnostic("ran")]

    return "DOCUMENTATION-999"


class TestNetworkSwitch:
    def test_off_by_default(self, tmp_charm: pathlib.Path, network_rule: str):
        make_full_charm(tmp_charm)
        report = _linter.lint(tmp_charm)
        assert network_rule not in {d.rule_id for d in report}
        assert report.skipped_network == [network_rule]

    def test_on(self, tmp_charm: pathlib.Path, network_rule: str):
        make_full_charm(tmp_charm)
        report = _linter.lint(tmp_charm, LintConfig(network=True))
        assert network_rule in {d.rule_id for d in report}
        assert report.skipped_network == []

    def test_ignored_rule_is_not_reported_as_skipped(
        self, tmp_charm: pathlib.Path, network_rule: str
    ):
        make_full_charm(tmp_charm)
        assert _linter.lint(tmp_charm, LintConfig(ignore=[network_rule])).skipped_network == []

    @pytest.mark.parametrize(
        ("config", "args", "runs"),
        [
            ("", [], False),
            ("", ["--network"], True),
            ("network = true", [], True),
            ("network = true", ["--no-network"], False),
            ("network = false", ["--network"], True),
            ('network = "true"', [], False),
        ],
    )
    def test_command_line_wins_over_config(
        self,
        tmp_charm: pathlib.Path,
        network_rule: str,
        capsys: pytest.CaptureFixture[str],
        config: str,
        args: list[str],
        runs: bool,
    ):
        make_full_charm(tmp_charm)
        (tmp_charm / "charmlint.toml").write_text(config)
        main([str(tmp_charm), "--format", "json", *args])
        output = capsys.readouterr()
        data = json.loads(output.out)
        assert (network_rule in {d["rule_id"] for d in data["diagnostics"]}) is runs
        skipped = [] if runs else [{"rule_id": network_rule, "reason": "network"}]
        assert data["skipped"] == skipped
        assert (f"Skipped {network_rule}" in output.err) is not runs

    def test_quiet_hides_the_skipped_rules(
        self, tmp_charm: pathlib.Path, network_rule: str, capsys: pytest.CaptureFixture[str]
    ):
        make_full_charm(tmp_charm)
        main([str(tmp_charm), "--quiet"])
        assert network_rule not in capsys.readouterr().err

    def test_other_rules_cannot_use_the_network(self, tmp_charm: pathlib.Path):
        make_full_charm(tmp_charm)
        with pytest.raises(RuntimeError, match="needs_network"):
            _ = _linter.build_context(tmp_charm).links
