"""The key proxy's path check and cost accounting."""

from __future__ import annotations

import http.client
import http.server
import json
import threading

import key_proxy
import pytest


def handler(path: str) -> key_proxy.Handler:
    h = object.__new__(key_proxy.Handler)
    h.path = path
    return h


@pytest.mark.parametrize(
    ("path", "clean"),
    [
        ("/api/v1/models", "/api/v1/models"),
        ("/api/v1/generation?id=abc", "/api/v1/generation"),
        ("http://evil.example/api/v1/models", None),
        ("//evil.example/api/v1/models", None),
        ("/api/v1/../../x", None),
        ("/api/v1/%2e%2e/x", None),
        ("/api//v1/models", None),
        ("/api\\v1", None),
    ],
)
def test_clean_path(path: str, clean: str | None) -> None:
    assert handler(path).clean_path() == clean


def test_target_re_encodes_the_query() -> None:
    assert handler("/api/v1/generation?id=a b&x=1").target() == "/api/v1/generation?id=a+b&x=1"


def test_cost_in_json() -> None:
    body = json.dumps({"usage": {"cost": 0.25}}).encode()
    assert key_proxy.Handler.cost_in(body) == 0.25


def test_cost_in_stream() -> None:
    body = (
        b'data: {"choices": []}\n\n'
        b'data: {"choices": [], "usage": {"cost": 0.5}}\n\n'
        b"data: [DONE]\n\n"
    )
    assert key_proxy.Handler.cost_in(body) == 0.5


def test_cost_in_json_that_mentions_a_stream() -> None:
    body = b'{"choices": [{"message": {"content": "send data: now"}}], "usage": {"cost": 0.25}}'
    assert key_proxy.Handler.cost_in(body) == 0.25


def test_cost_in_without_usage() -> None:
    assert key_proxy.Handler.cost_in(b'{"choices": []}') == 0.0


def test_cost_of_tokens_without_a_cost() -> None:
    usage = {"prompt_tokens": 1000, "completion_tokens": 500}
    assert key_proxy.cost_of(usage) == pytest.approx(1500 * key_proxy.FALLBACK_USD_PER_TOKEN)


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(key_proxy.State, "models", frozenset({"z-ai/glm-5.3"}))
    monkeypatch.setattr(key_proxy.State, "routing", key_proxy.pins())


def request(**extra: object) -> dict:
    return {"model": "z-ai/glm-5.3", "messages": [{"role": "user", "content": "hi"}], **extra}


@pytest.mark.usefixtures("models")
def test_prepare_pins_the_provider_and_caps_the_output() -> None:
    data, reserve = key_proxy.prepare(request(provider={"only": ["cheap"]}, max_tokens=True))
    sent = json.loads(data)
    assert sent["provider"] == {**key_proxy.ROUTING["z-ai/glm-5.3"], **key_proxy.REQUIRED_ROUTING}
    assert sent["max_tokens"] == key_proxy.MAX_OUTPUT_TOKENS
    assert reserve > key_proxy.MAX_OUTPUT_TOKENS * key_proxy.RESERVE_USD_PER_OUTPUT_TOKEN


@pytest.mark.usefixtures("models")
@pytest.mark.parametrize(
    "body",
    [
        {"model": "openai/gpt-5", "messages": []},
        request(tools=[{"type": "openrouter:web_search"}]),
        request(tools=[{"type": "openrouter:subagent", "parameters": {"model": "x/y"}}]),
        request(messages=[{"role": "user", "content": [{"type": "file", "file": {}}]}]),
        request(
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": "https://evil.example"}}
                    ],
                }
            ]
        ),
    ],
)
def test_prepare_refuses(body: dict) -> None:
    with pytest.raises(PermissionError):
        key_proxy.prepare(body)


@pytest.mark.usefixtures("models")
def test_prepare_allows_function_tools_and_inline_images() -> None:
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    body = request(
        tools=[{"type": "function", "function": {"name": "read"}}],
        messages=[{"role": "user", "content": [{"type": "text", "text": "x"}, image]}],
    )
    key_proxy.prepare(body)


def test_the_pipeline_can_ask_what_has_been_spent(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.server
    import threading
    import urllib.request

    monkeypatch.setattr(key_proxy.State, "spent", 1.5)
    monkeypatch.setattr(key_proxy.State, "reserved", 0.25)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), key_proxy.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/proxy/spent"
        with urllib.request.urlopen(url, timeout=5) as r:
            assert json.loads(r.read()) == {"spent": 1.5, "reserved": 0.25}
    finally:
        server.shutdown()


def test_headers_the_proxy_sets_go_upstream_once(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client
    import http.server
    import threading

    sent: list[dict[str, str]] = []

    class Upstream:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def connect(self) -> None:
            pass

        def request(self, *_: object, headers: dict[str, str], **__: object) -> None:
            sent.append(headers)
            raise http.client.HTTPException("stop here")

        def close(self) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), key_proxy.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    monkeypatch.setattr(http.client, "HTTPSConnection", Upstream)
    monkeypatch.setattr(key_proxy.State, "budget", 10.0)
    monkeypatch.setattr(key_proxy.State, "models", frozenset({"a/b"}))
    monkeypatch.setattr(key_proxy.State, "spent", 0.0)
    monkeypatch.setattr(key_proxy.State, "reserved", 0.0)
    try:
        client.request(
            "POST",
            "/api/v1/chat/completions",
            body=json.dumps({"model": "a/b", "messages": []}),
            headers={"content-type": "application/json", "accept-encoding": "gzip"},
        )
        assert client.getresponse().status == 502
    finally:
        client.close()
        server.shutdown()
    [headers] = sent
    names = [k.lower() for k in headers]
    assert names.count("content-type") == 1
    assert names.count("accept-encoding") == 1
    assert headers["Accept-Encoding"] == "identity"


def _through_the_proxy(
    monkeypatch: pytest.MonkeyPatch, reason: str, headers: list[tuple[str, str]]
) -> http.client.HTTPResponse:
    """Send a request through the proxy to an upstream that answers with *reason* and *headers*."""

    class Response:
        status = 200

        def __init__(self) -> None:
            self.reason = reason
            self.chunks = [b"{}"]

        def getheaders(self) -> list[tuple[str, str]]:
            return headers

        def read1(self, _: int) -> bytes:
            return self.chunks.pop() if self.chunks else b""

    class Upstream:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def connect(self) -> None:
            pass

        def request(self, *_: object, **__: object) -> None:
            pass

        def getresponse(self) -> Response:
            return Response()

        def close(self) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), key_proxy.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    monkeypatch.setattr(http.client, "HTTPSConnection", Upstream)
    monkeypatch.setattr(key_proxy.State, "budget", 10.0)
    monkeypatch.setattr(key_proxy.State, "spent", 0.0)
    monkeypatch.setattr(key_proxy.State, "reserved", 0.0)
    try:
        client.request("GET", "/api/v1/models")
        resp = client.getresponse()
        assert resp.read() == b"{}"
    finally:
        client.close()
        server.shutdown()
    return resp


def test_a_folded_upstream_header_is_unfolded(monkeypatch: pytest.MonkeyPatch) -> None:
    # This is what `http.client` gives for an obsolete line folding.
    resp = _through_the_proxy(monkeypatch, "OK", [("X-Folded", "a\r\n b")])
    assert resp.getheader("X-Folded") == "a  b"


def test_a_line_break_in_an_upstream_header_cannot_start_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resp = _through_the_proxy(monkeypatch, "OK", [("X-Folded", "a\r\nX-Injected: 1")])
    assert resp.getheader("X-Folded") == "a X-Injected: 1"
    assert resp.getheader("X-Injected") is None


def test_a_line_break_in_the_upstream_reason_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    # `http.client` keeps a bare CR in the reason phrase.
    resp = _through_the_proxy(monkeypatch, "OK\rX-Injected: 1", [])
    assert resp.status == 200
    assert resp.reason == "OK X-Injected: 1"
    assert resp.getheader("X-Injected") is None


def test_a_request_once_the_budget_is_spent_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client
    import http.server
    import threading

    def upstream(*_: object, **__: object) -> None:
        raise AssertionError("nothing should be sent upstream")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), key_proxy.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    monkeypatch.setattr(http.client, "HTTPSConnection", upstream)
    monkeypatch.setattr(key_proxy.State, "budget", 10.0)
    monkeypatch.setattr(key_proxy.State, "models", frozenset({"a/b"}))
    monkeypatch.setattr(key_proxy.State, "spent", 9.5)
    monkeypatch.setattr(key_proxy.State, "reserved", 0.5)
    try:
        client.request(
            "POST",
            "/api/v1/chat/completions",
            body=json.dumps({"model": "a/b", "messages": []}),
            headers={"Content-Type": "application/json"},
        )
        assert client.getresponse().status == 402
    finally:
        client.close()
        server.shutdown()
    assert key_proxy.State.reserved == 0.5


def test_every_pin_keeps_no_data_and_has_no_fallbacks() -> None:
    overrides = json.dumps({"routing": {"a/b": {"only": ["p"]}}})
    for pin in key_proxy.pins(overrides).values():
        assert pin["zdr"] is True
        assert pin["allow_fallbacks"] is False


def test_an_override_replaces_a_pin_and_adds_one() -> None:
    overrides = {
        "stages": {"plan": "a/b"},
        "routing": {
            "z-ai/glm-5.3": {"only": ["other"]},
            "a/b": {"only": ["p"], "quantizations": ["fp8", "bf16"]},
        },
    }
    routing = key_proxy.pins(json.dumps(overrides))
    assert routing["z-ai/glm-5.3"] == {"only": ["other"], **key_proxy.REQUIRED_ROUTING}
    assert routing["a/b"]["quantizations"] == ["fp8", "bf16"]
    assert routing["moonshotai/kimi-k2.7-code"]["only"] == ["coreweave"]


@pytest.mark.parametrize("overrides", ["", "  ", "{}", '{"routing": {}}'])
def test_no_override_leaves_the_pins(overrides: str) -> None:
    assert key_proxy.pins(overrides).keys() == key_proxy.ROUTING.keys()


@pytest.mark.parametrize(
    "overrides",
    [
        "not json",
        "[]",
        {"models": {}},
        {"routing": []},
        {"routing": {"a/b": ["p"]}},
        {"routing": {"a/b": {}}},
        {"routing": {"a/b": {"only": "p"}}},
        {"routing": {"a/b": {"only": []}}},
        {"routing": {"a/b": {"only": ["p", "q"]}}},
        {"routing": {"a/b": {"only": [""]}}},
        {"routing": {"a/b": {"only": ["p"], "quantizations": "fp8"}}},
        {"routing": {"a/b": {"only": ["p"], "quantizations": []}}},
        {"routing": {"a/b": {"only": ["p"], "zdr": False}}},
        {"routing": {"a/b": {"only": ["p"], "allow_fallbacks": True}}},
        {"routing": {"a/b": {"only": ["p"], "order": ["q"]}}},
    ],
)
def test_an_override_that_isnt_valid_is_refused(overrides: object) -> None:
    text = overrides if isinstance(overrides, str) else json.dumps(overrides)
    with pytest.raises(ValueError):
        key_proxy.pins(text)
