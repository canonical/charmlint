"""The key proxy's path check and cost accounting."""

from __future__ import annotations

import http.client
import json

import key_proxy
import pytest
import run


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


class Response:
    """An upstream response: a status, headers, and the body in chunks."""

    def __init__(self, status: int, content_type: str, chunks: list[bytes]) -> None:
        self.status = status
        self.reason = "OK" if status == 200 else "Error"
        self.content_type = content_type
        self.chunks = list(chunks)

    def getheaders(self) -> list[tuple[str, str]]:
        return [("Content-Type", self.content_type)]

    def getheader(self, name: str) -> str | None:
        return self.content_type if name.lower() == "content-type" else None

    def read1(self, _: int) -> bytes:
        return self.chunks.pop(0) if self.chunks else b""

    def read(self) -> bytes:
        data = b"".join(self.chunks)
        self.chunks.clear()
        return data


def stream(*events: dict | str) -> list[bytes]:
    """An SSE stream: a keepalive comment, then each event, split mid-line."""
    lines = [b": OPENROUTER PROCESSING\n\n"]
    for event in events:
        data = event if isinstance(event, str) else json.dumps(event)
        lines.append(f"data: {data}\n\n".encode())
    body = b"".join(lines)
    return [body[:30], body[30:]]


ERROR = {
    "error": {"code": 502, "message": "Upstream error from X: no capacity available"},
    "choices": [{"index": 0, "delta": {"content": ""}, "finish_reason": "error"}],
}
CONTENT = {"choices": [{"index": 0, "delta": {"content": "hello"}}]}
USAGE = {"choices": [], "usage": {"cost": 0.25, "prompt_tokens": 10, "completion_tokens": 2}}


@pytest.fixture(autouse=True)
def no_exhausted_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(key_proxy.State, "exhausted", set())


def proxy_with(
    monkeypatch: pytest.MonkeyPatch,
    responses: list[Response | OSError | http.client.HTTPException],
    *,
    stream: bool = True,
    status: int = 200,
) -> tuple[bytes, list[bytes]]:
    """POST through the proxy to an upstream giving `responses` in turn.

    An OSError in `responses` is raised by that attempt's `connect()`, and an
    HTTPException by its `getresponse()`.
    `stream` is whether the request asks for a stream, and `status` is the one
    that pi should get.

    Returns the body pi gets and the requests that went upstream.
    """
    import http.client
    import http.server
    import threading

    sent: list[bytes] = []

    class Upstream:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def connect(self) -> None:
            if isinstance(error := responses[0], OSError):
                responses.pop(0)
                raise error

        def request(self, *_: object, body: bytes, **__: object) -> None:
            sent.append(body)

        def getresponse(self) -> Response:
            response = responses.pop(0)
            if isinstance(response, http.client.HTTPException):
                raise response
            assert isinstance(response, Response)
            return response

        def close(self) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), key_proxy.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    monkeypatch.setattr(http.client, "HTTPSConnection", Upstream)
    monkeypatch.setattr(key_proxy, "RETRY_DELAYS", (0.01, 0.01))
    monkeypatch.setattr(key_proxy, "KEEPALIVE_SECONDS", 0.005)
    monkeypatch.setattr(key_proxy.State, "budget", 10.0)
    monkeypatch.setattr(key_proxy.State, "models", frozenset({"a/b"}))
    monkeypatch.setattr(key_proxy.State, "routing", {})
    monkeypatch.setattr(key_proxy.State, "spent", 0.0)
    monkeypatch.setattr(key_proxy.State, "reserved", 0.0)
    try:
        client.request(
            "POST",
            "/api/v1/chat/completions",
            body=json.dumps({"model": "a/b", "messages": [], "stream": stream}),
            headers={"Content-Type": "application/json"},
        )
        response = client.getresponse()
        assert response.status == status
        received = response.read()
    finally:
        client.close()
        server.shutdown()
    return received, sent


SSE = "text/event-stream"


def test_a_stream_that_starts_with_an_error_is_sent_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    received, sent = proxy_with(
        monkeypatch,
        [Response(200, SSE, stream(ERROR)), Response(200, SSE, stream(CONTENT, USAGE, "[DONE]"))],
    )
    assert len(sent) == 2
    assert sent[0] == sent[1]
    assert b"no capacity" not in received
    assert b'"hello"' in received
    assert b"[DONE]" in received
    # Only comments reached pi before the retried stream's events.
    before = received[: received.index(b"data:")]
    assert all(not line or line.startswith(b":") for line in before.split(b"\n"))
    assert b": waiting to retry" in before
    # pi doesn't see the error, so the log has to say what it was.
    log = capsys.readouterr().err
    assert '"code": 502, "message": "Upstream error from X: no capacity available"' in log
    assert key_proxy.State.spent == pytest.approx(0.25)
    assert key_proxy.State.reserved == pytest.approx(0.0)


def test_the_last_error_reaches_pi_and_isnt_charged(monkeypatch: pytest.MonkeyPatch) -> None:
    received, sent = proxy_with(monkeypatch, [Response(200, SSE, stream(ERROR)) for _ in range(3)])
    assert len(sent) == 3
    assert received.count(b"no capacity") == 1
    assert key_proxy.State.spent == 0.0
    assert key_proxy.State.reserved == pytest.approx(0.0)


def test_a_logged_error_is_cut_short_and_on_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    long = {"error": {"code": 502, "message": "x" * 5000}}
    fake_line = b'{"error": {"message": "overloaded\\nOpenRouter error: 500 made up"}}'
    proxy_with(
        monkeypatch,
        [
            Response(200, SSE, stream(long)),
            Response(503, "application/json", [fake_line]),
            Response(200, SSE, stream(CONTENT, USAGE, "[DONE]")),
        ],
    )
    log = capsys.readouterr().err
    errors = [line for line in log.splitlines() if "OpenRouter error: " in line]
    assert len(errors) == 2
    assert all(len(line) < 400 for line in errors)


@pytest.mark.parametrize("status", [408, 429, 503])
def test_a_retry_answered_with_an_error_status_is_sent_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], status: int
) -> None:
    unavailable = Response(status, "application/json", [b'{"error": {"message": "overloaded"}}'])
    received, sent = proxy_with(
        monkeypatch,
        [
            Response(200, SSE, stream(ERROR)),
            unavailable,
            Response(200, SSE, stream(CONTENT, USAGE, "[DONE]")),
        ],
    )
    assert len(sent) == 3
    assert b"overloaded" not in received
    assert f"OpenRouter error: {status} overloaded" in capsys.readouterr().err
    assert b'"hello"' in received
    assert key_proxy.State.spent == pytest.approx(0.25)
    assert key_proxy.State.reserved == pytest.approx(0.0)


@pytest.mark.parametrize("status", [408, 429, 503])
def test_a_first_answer_with_an_error_status_is_sent_again(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    unavailable = Response(status, "application/json", [b'{"error": {"message": "overloaded"}}'])
    received, sent = proxy_with(
        monkeypatch,
        [unavailable, Response(200, SSE, stream(CONTENT, USAGE, "[DONE]"))],
    )
    assert len(sent) == 2
    assert received.startswith(b": waiting to retry")
    assert b"overloaded" not in received
    assert b'"hello"' in received
    assert key_proxy.State.spent == pytest.approx(0.25)
    assert key_proxy.State.reserved == pytest.approx(0.0)


def test_a_request_that_isnt_for_a_stream_isnt_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without a stream, pi can't be sent comments while the proxy waits.
    error = b'{"error": {"code": 503, "message": "overloaded"}}'
    received, sent = proxy_with(
        monkeypatch, [Response(503, "application/json", [error])], stream=False, status=503
    )
    assert len(sent) == 1
    assert received == error
    assert key_proxy.State.spent == 0.0


def test_a_retry_that_is_refused_for_credit_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    no_credit = b'{"error": {"code": 402, "message": "This request requires more credits"}}'
    received, sent = proxy_with(
        monkeypatch,
        [
            Response(429, "application/json", [b'{"error": {"message": "overloaded"}}']),
            Response(402, "application/json", [no_credit]),
        ],
    )
    assert len(sent) == 2
    event = json.loads(received.split(b"data: ")[1])
    assert event["error"]["code"] == 402
    # pi reports only the message, and run.py reads it.
    assert run.out_of_credit([event["error"]["message"]]) == "the OpenRouter key is out of credit"


def test_a_request_goes_through_the_pauses_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    error = b'{"error": {"code": 429, "message": "Provider returned error"}}'
    received, sent = proxy_with(
        monkeypatch, [Response(429, "application/json", [error]) for _ in range(3)]
    )
    assert len(sent) == 3
    assert b'"code": 429' in received
    # pi sends the same request again, because of the error's message.
    received, again = proxy_with(
        monkeypatch, [Response(429, "application/json", [error])], status=429
    )
    assert again == sent[:1]
    assert received == error


def test_only_error_statuses_end_with_the_last_error(monkeypatch: pytest.MonkeyPatch) -> None:
    received, sent = proxy_with(
        monkeypatch,
        [
            Response(429, "application/json", [b'{"error": {"message": "rate limited"}}'])
            for _ in range(3)
        ],
    )
    assert len(sent) == 3
    events = [line for line in received.split(b"\n") if line.startswith(b"data:")]
    assert [json.loads(line[5:]) for line in events] == [
        {"error": {"code": 429, "message": "429: rate limited"}}
    ]
    assert key_proxy.State.spent == 0.0
    assert key_proxy.State.reserved == pytest.approx(0.0)


def test_a_last_retry_answered_with_an_error_status_reaches_pi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received, sent = proxy_with(
        monkeypatch,
        [
            Response(200, SSE, stream(ERROR)),
            Response(429, "application/json", [b'{"error": {"message": "rate limited"}}']),
            Response(503, "application/json", [b'{"error": {"message": "overloaded"}}']),
        ],
    )
    assert len(sent) == 3
    events = [line for line in received.split(b"\n") if line.startswith(b"data:")]
    assert [json.loads(line[5:]) for line in events] == [
        {"error": {"code": 503, "message": "503: overloaded"}}
    ]
    assert key_proxy.State.spent == 0.0
    assert key_proxy.State.reserved == pytest.approx(0.0)


def test_pi_going_away_while_waiting_isnt_charged(monkeypatch: pytest.MonkeyPatch) -> None:
    def gone(*_: object) -> None:
        raise BrokenPipeError

    monkeypatch.setattr(key_proxy.Handler, "wait", gone)
    with pytest.raises(http.client.IncompleteRead):
        proxy_with(monkeypatch, [Response(200, SSE, stream(ERROR))])
    assert key_proxy.State.spent == 0.0
    assert key_proxy.State.reserved == pytest.approx(0.0)


def test_a_retry_that_cant_connect_ends_with_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    received, sent = proxy_with(
        monkeypatch, [Response(200, SSE, stream(ERROR)), ConnectionRefusedError()]
    )
    assert len(sent) == 1
    events = [line for line in received.split(b"\n") if line.startswith(b"data:")]
    assert [json.loads(line[5:]) for line in events] == [
        {"error": {"code": 502, "message": "502: couldn't reach OpenRouter"}}
    ]
    assert key_proxy.State.spent == 0.0
    assert key_proxy.State.reserved == pytest.approx(0.0)


def test_a_retry_that_is_dropped_ends_with_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    received, sent = proxy_with(
        monkeypatch, [Response(200, SSE, stream(ERROR)), http.client.BadStatusLine("")]
    )
    assert len(sent) == 2
    events = [line for line in received.split(b"\n") if line.startswith(b"data:")]
    assert [json.loads(line[5:]) for line in events] == [
        {"error": {"code": 502, "message": "502: upstream error"}}
    ]
    # The retry was sent, so it may have been billed: the reservation is charged.
    _, reserve = key_proxy.prepare({"model": "a/b", "messages": [], "stream": True})
    assert key_proxy.State.spent == pytest.approx(reserve)
    assert key_proxy.State.reserved == pytest.approx(0.0)


def test_a_stream_dropped_after_content_gets_no_error_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Dropped(Response):
        def read1(self, _: int) -> bytes:
            if not self.chunks:
                raise ConnectionResetError
            return super().read1(_)

    # It could land in the middle of an event, so pi gets a stream that's cut short.
    with pytest.raises(http.client.IncompleteRead) as cut:
        proxy_with(monkeypatch, [Dropped(200, SSE, stream(CONTENT))])
    assert b'"hello"' in cut.value.partial
    assert b"upstream error" not in cut.value.partial


def test_pi_going_away_before_the_response_is_charged(monkeypatch: pytest.MonkeyPatch) -> None:
    def gone(*_: object) -> None:
        raise BrokenPipeError

    monkeypatch.setattr(key_proxy.Handler, "send_error", gone)
    with pytest.raises(http.client.RemoteDisconnected):
        proxy_with(monkeypatch, [http.client.BadStatusLine("")])
    _, reserve = key_proxy.prepare({"model": "a/b", "messages": [], "stream": True})
    assert key_proxy.State.spent == pytest.approx(reserve)
    assert key_proxy.State.reserved == pytest.approx(0.0)


def test_the_providers_own_message_is_logged_and_reaches_pi(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    error = {
        "code": 429,
        "message": "Provider returned error",
        "metadata": {"raw": "a/b is temporarily rate-limited upstream"},
    }
    body = json.dumps({"error": error}).encode()
    received, _ = proxy_with(
        monkeypatch, [Response(429, "application/json", [body]) for _ in range(3)]
    )
    message = "Provider returned error (a/b is temporarily rate-limited upstream)"
    assert f"OpenRouter error: 429 {message}" in capsys.readouterr().err
    assert json.loads(received.split(b"data: ")[1])["error"]["message"] == f"429: {message}"


def test_an_error_that_isnt_transient_isnt_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    too_long = {"error": {"code": 400, "message": "context length exceeded"}}
    received, sent = proxy_with(monkeypatch, [Response(200, SSE, stream(too_long))])
    assert len(sent) == 1
    assert b"context length exceeded" in received
    assert b": waiting to retry" not in received
    assert key_proxy.State.spent == 0.0
    assert key_proxy.State.reserved == pytest.approx(0.0)


def test_an_error_after_content_isnt_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    received, sent = proxy_with(monkeypatch, [Response(200, SSE, stream(CONTENT, ERROR))])
    assert len(sent) == 1
    assert b'"hello"' in received
    assert b"no capacity" in received
    # Content was streamed, so it may have been billed: the reservation is charged.
    _, reserve = key_proxy.prepare({"model": "a/b", "messages": [], "stream": True})
    assert key_proxy.State.spent == pytest.approx(reserve)
    assert key_proxy.State.reserved == pytest.approx(0.0)


def test_a_stream_without_an_error_goes_through_once(monkeypatch: pytest.MonkeyPatch) -> None:
    received, sent = proxy_with(
        monkeypatch, [Response(200, SSE, stream(CONTENT, USAGE, "[DONE]"))]
    )
    assert len(sent) == 1
    assert received.startswith(b": OPENROUTER PROCESSING")
    assert key_proxy.State.spent == pytest.approx(0.25)


def test_a_plain_json_response_isnt_held_back(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.dumps({"choices": [{"message": {"content": "hi"}}], "usage": {"cost": 0.1}})
    received, sent = proxy_with(monkeypatch, [Response(200, "application/json", [body.encode()])])
    assert len(sent) == 1
    assert json.loads(received)["usage"]["cost"] == 0.1
    assert key_proxy.State.spent == pytest.approx(0.1)


@pytest.mark.parametrize(
    ("line", "error"),
    [
        (b'data: {"error": {"message": "no capacity"}}', True),
        (b'data: {"error": null, "choices": []}', False),
        (b'data: {"choices": []}', False),
        (b"data: [DONE]", False),
        (b"data: not json", False),
    ],
)
def test_is_error(line: bytes, error: bool) -> None:
    assert key_proxy.is_error(line) is error


@pytest.mark.parametrize(
    ("line", "retryable"),
    [
        (b'data: {"error": {"code": 502, "message": "no capacity"}}', True),
        (b'data: {"error": {"code": 429, "message": "rate limited"}}', True),
        (b'data: {"error": {"code": 408, "message": "timed out"}}', True),
        (b'data: {"error": {"code": "503"}}', True),
        (b'data: {"error": {"message": "no code"}}', True),
        (b'data: {"error": "overloaded"}', True),
        (b'data: {"error": null}', False),
        (b'data: {"error": {"code": 400, "message": "too long"}}', False),
        (b'data: {"error": {"code": 401}}', False),
        (b'data: {"choices": []}', False),
        (b"data: not json", False),
    ],
)
def test_is_retryable(line: bytes, retryable: bool) -> None:
    assert key_proxy.is_retryable(line) is retryable
