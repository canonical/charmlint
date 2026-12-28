"""Hold the OpenRouter key outside the agent's reach, and hold the agent to its budget.

The proxy runs as its own user and reads the key from standard input, so it is
in neither its environment nor its command line. The agent's tools run as
another user, and pi is pointed here with a placeholder key. Everything the
runner enforces lives here, because the agent can rewrite or stop anything
running as its own user:

- only the listed models, each pinned to one zero-data-retention provider;
- no fallback models, plugins (such as web search), routing overrides,
  server-side tools or files and images for OpenRouter to fetch: they reach
  other models or the network, or are billed in ways the reservation
  doesn't cover;
- a spending cap, from the cost OpenRouter reports for each response. Each
  request reserves a worst-case cost before it is sent, and a response that
  doesn't finish is charged that reservation, so cutting streams short or
  sending many requests at once doesn't get past the cap;
- a few requests at a time;
- a request for a stream that fails before any content (a provider out of
  capacity or limiting requests, for instance), is sent again to the same
  provider after a pause, up to a few times, so a short outage doesn't end the
  agent's work. The failure can be an HTTP status or the stream's first event.
  Only SSE comments reach pi until the stream has content, and a comment is
  sent while waiting, so pi's idle timeout doesn't end the request first. pi
  may send a request again after the last failure, and that isn't retried here;
- only paths on openrouter.ai, with the Host header the proxy sets.

    echo "$KEY" | python3 key_proxy.py --port 8787 --budget 9 --models a/b,c/d \\
        [--overrides "$AGENT_MODELS"] &
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import http.server
import json
import ssl
import sys
import threading
import time
import urllib.parse

UPSTREAM = "openrouter.ai"
POST_PATHS = {"/api/v1/chat/completions"}
GET_PATHS = {"/api/v1/models", "/api/v1/generation"}
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "authorization",
    "content-length",
    "accept-encoding",
}
# Pin each model to one provider that keeps no data (OpenRouter's ZDR): the
# organisation's OpenRouter guardrail refuses every other endpoint, the
# first-party ones included. The provider is one that serves the model at its
# released precision, since the cheap ones serve these models at fp4, and
# routing between providers is the largest source of run-to-run variation.
# `quantizations`, and the `zdr` that `pins` adds, make a provider that changes
# either fail the request rather than serve it differently. `order` is not
# honoured reliably once other filters apply; `only` is. The pipeline asks for
# the same routing (run.py uses `pins` too), and the proxy sets it whatever was
# asked. The AGENT_MODELS repository variable can add or replace pins.
ROUTING = {
    "z-ai/glm-5.3": {"only": ["sail-research"], "quantizations": ["fp8"]},
    # Kimi K2 models are released at int4.
    "moonshotai/kimi-k2.7-code": {"only": ["coreweave"], "quantizations": ["int4"]},
}
# What every pin gets, whatever an override says.
REQUIRED_ROUTING = {"zdr": True, "allow_fallbacks": False}
# When a response carries token counts but no cost, assume a price above any
# allowed model's, so the cap errs towards stopping early.
FALLBACK_USD_PER_TOKEN = 10 / 1_000_000
# The reservation for a request: its body length as an upper bound on input
# tokens, and the output cap, both at prices above any allowed model's.
RESERVE_USD_PER_INPUT_BYTE = 2 / 1_000_000
RESERVE_USD_PER_OUTPUT_TOKEN = 10 / 1_000_000
MAX_OUTPUT_TOKENS = 32768
# The pauses before each retry of a stream that failed before any content. Every
# retry goes to the same pinned provider, so a model's output doesn't change
# with the provider that served it; about eight minutes in all covers a short
# outage without using much of a run's deadline.
RETRY_DELAYS = (15, 30, 60, 120, 240)
# How often a comment is sent while waiting to retry: well inside pi's idle
# timeout (five minutes) for an HTTP response.
KEEPALIVE_SECONDS = 15
# How much of an error to log before retrying: pi never sees it, so the log is
# the only place that says why a run spent its time waiting.
LOGGED_ERROR_CHARS = 300


class State:
    key = ""
    budget = 0.0
    models: frozenset[str] = frozenset()
    routing: dict[str, dict] = {}
    spent = 0.0
    reserved = 0.0
    lock = threading.Lock()
    slots = threading.BoundedSemaphore(4)
    # Hashes of the requests that have been through every pause in RETRY_DELAYS.
    exhausted: set[bytes] = set()


def cost_of(usage: dict) -> float:
    if isinstance(usage.get("cost"), (int, float)):
        return float(usage["cost"])
    tokens = (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)
    return tokens * FALLBACK_USD_PER_TOKEN


def pins(overrides: str = "") -> dict[str, dict]:
    """Each model's routing: ROUTING, with the pins in an AGENT_MODELS value on top.

    An override names one provider and, optionally, the quantizations to accept.
    It can't allow fallbacks or endpoints that keep data. ValueError, with the
    reason, for a value that isn't valid.
    """
    data = json.loads(overrides) if overrides.strip() else {}
    if not isinstance(data, dict) or set(data) - {"stages", "routing"}:
        raise ValueError("AGENT_MODELS is a JSON object with `stages` and `routing`")
    given = data.get("routing", {})
    if not isinstance(given, dict):
        raise ValueError("AGENT_MODELS `routing` maps models to their pins")
    for model, pin in given.items():
        if not isinstance(pin, dict) or set(pin) - {"only", "quantizations"}:
            raise ValueError(f"{model}: a pin has only `only` and `quantizations`")
        if not is_names(pin.get("only")) or len(pin["only"]) != 1:
            raise ValueError(f"{model}: `only` names exactly one provider")
        if "quantizations" in pin and not is_names(pin["quantizations"]):
            raise ValueError(f"{model}: `quantizations` is a list of names")
    return {model: {**pin, **REQUIRED_ROUTING} for model, pin in {**ROUTING, **given}.items()}


def is_error(line: bytes) -> bool:
    """Whether an SSE data line is an error event, as OpenRouter sends mid-stream."""
    with contextlib.suppress(ValueError):
        doc = json.loads(line[5:])
        return isinstance(doc, dict) and doc.get("error") is not None
    return False


def is_transient(status: int) -> bool:
    """Whether a request that failed with this status might succeed if sent again."""
    return status in (408, 429) or status >= 500


def is_retryable(line: bytes) -> bool:
    """Whether an SSE error event is worth sending the request again for.

    A 408, 429 or 5xx is, and so is an error without a code. Anything else, such as
    a 400 for a request that's too long, would only fail again.
    """
    with contextlib.suppress(ValueError):
        doc = json.loads(line[5:])
        error = doc.get("error") if isinstance(doc, dict) else None
        if error is None:
            return False
        code = error.get("code") if isinstance(error, dict) else None
        if isinstance(code, str) and code.isdigit():
            code = int(code)
        return code is None or (isinstance(code, int) and is_transient(code))
    return False


def error_message(data: bytes, default: str) -> str:
    """The message in an OpenRouter error body, or `default` if it has none.

    The provider's own message is added when there is one, because OpenRouter's
    can be only "Provider returned error".
    """
    with contextlib.suppress(ValueError):
        doc = json.loads(data)
        error = doc.get("error") if isinstance(doc, dict) else None
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            metadata = error.get("metadata")
            raw = metadata.get("raw") if isinstance(metadata, dict) else None
            if isinstance(raw, str) and raw:
                return f"{error['message']} ({raw[:LOGGED_ERROR_CHARS]})"
            return error["message"]
    return default


def is_names(value: object) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v for v in value)


def prepare(body: object) -> tuple[bytes, float]:
    """The request to send upstream, and what to reserve for it.

    PermissionError, with the reason, for a request that isn't allowed.
    """
    model = body.get("model") if isinstance(body, dict) else None
    if not isinstance(body, dict) or model not in State.models:
        raise PermissionError("model not allowed")
    for field in ("models", "plugins", "route", "provider", "usage", "web_search_options"):
        body.pop(field, None)
    tools = body.get("tools")
    if tools is not None and (
        not isinstance(tools, list)
        or any(not isinstance(t, dict) or t.get("type") != "function" for t in tools)
    ):
        raise PermissionError("only function tools are allowed")
    for message in body.get("messages") or []:
        content = message.get("content") if isinstance(message, dict) else None
        for part in content if isinstance(content, list) else []:
            kind = part.get("type") if isinstance(part, dict) else None
            url = str((part.get("image_url") or {}).get("url", "")) if kind == "image_url" else ""
            if kind != "text" and not (kind == "image_url" and url.startswith("data:")):
                raise PermissionError(f"content of type {kind} isn't allowed")
    if routing := State.routing.get(model):
        body["provider"] = routing
    # Always report the cost, so the cap can count it.
    body["usage"] = {"include": True}
    requested = body.pop("max_completion_tokens", None) or body.get("max_tokens")
    # type(), not isinstance: True is an int.
    if type(requested) is not int or not 0 < requested <= MAX_OUTPUT_TOKENS:
        requested = MAX_OUTPUT_TOKENS
    body["max_tokens"] = requested
    data = json.dumps(body).encode()
    return data, len(data) * RESERVE_USD_PER_INPUT_BYTE + requested * RESERVE_USD_PER_OUTPUT_TOKEN


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # Whether pi has been sent the response's status and headers.
    responded = False
    # Whether pi has been sent more than comments, so an error event can't follow.
    content_sent = False

    def do_GET(self) -> None:
        if self.path == "/proxy/spent":
            # For the pipeline's own budget check: it doesn't see every call.
            with State.lock:
                data = json.dumps({"spent": State.spent, "reserved": State.reserved}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.clean_path() not in GET_PATHS:
            self.send_error(403, "not forwarded")
            return
        self.forward(None)

    def do_POST(self) -> None:
        if self.clean_path() not in POST_PATHS:
            self.send_error(403, "not forwarded")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length))
        except ValueError:
            self.send_error(400, "bad Content-Length or not JSON")
            return
        try:
            data, reserve = prepare(body)
        except PermissionError as e:
            self.send_error(403, str(e))
            return
        # Only a stream can be kept open with comments while waiting.
        self.forward(data, reserve, can_retry=body.get("stream") is True)

    def clean_path(self) -> str | None:
        """The path and query to send upstream, or None if it tries to escape.

        Only an origin-form target (``/path?query``) is accepted: an absolute
        URL would name another host for the request that carries the key.
        """
        if not self.path.startswith("/") or self.path.startswith("//"):
            return None
        parts = urllib.parse.urlsplit(self.path)
        if parts.scheme or parts.netloc:
            return None
        path = parts.path
        if ".." in path or "%" in path or "//" in path or "\\" in path:
            return None
        return path

    def target(self) -> str:
        """The upstream request target: the checked path, and the query re-encoded."""
        path = self.clean_path()
        if path is None:
            raise ValueError("the path was not checked")
        query = urllib.parse.urlencode(
            urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query)
        )
        return f"{path}?{query}" if query else path

    def forward(self, body: bytes | None, reserve: float = 0.0, can_retry: bool = False) -> None:
        # Drop the client's copies of the headers set below, whatever their
        # case, so each goes upstream once.
        own = {"accept-encoding", "content-type"}
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP | own}
        headers["Host"] = UPSTREAM
        headers["Authorization"] = f"Bearer {State.key}"
        headers["Accept-Encoding"] = "identity"
        if body is not None:
            headers["Content-Type"] = "application/json"
        with State.slots:
            # Check and reserve once this request holds a slot, so requests
            # queued while nothing was spent can't all get through.
            with State.lock:
                if State.spent + State.reserved >= State.budget:
                    self.send_error(402, f"budget of ${State.budget:.2f} spent")
                    return
                State.reserved += reserve
            cost = 0.0
            unfinished = False
            self.responded = False
            self.content_sent = False
            # pi sends a request again, unchanged, after some errors. Without this,
            # each of those would wait through all the pauses again.
            digest = hashlib.sha256(body or b"").digest()
            can_retry = can_retry and digest not in State.exhausted
            try:
                for delay in (*RETRY_DELAYS, None):
                    retry = can_retry and delay is not None
                    if can_retry and delay is None:
                        State.exhausted.add(digest)
                    outcome, spent = self.attempt(body, headers, reserve, retry=retry)
                    cost += spent
                    if outcome != "retry" or delay is None:
                        break
                    self.log_message("OpenRouter answered with an error; retrying in %ds", delay)
                    try:
                        self.wait(delay)
                    except OSError as e:
                        # Only failed attempts, which aren't billed, came before.
                        self.log_error("pi went away while waiting to retry: %s", e)
                        self.close_connection = True
                        break
            except (OSError, http.client.HTTPException) as e:
                self.log_error("upstream error: %s", e)
                unfinished = True
                self.close_connection = True
                # pi may be what went away, and it still has to be charged for.
                with contextlib.suppress(OSError):
                    if not self.responded:
                        self.send_error(502, "upstream error")
                    elif not self.content_sent:
                        self.end_with_error(502, "upstream error")
            finally:
                # A response that didn't finish may still have been billed:
                # charge what was reserved for it.
                self.charge(cost + reserve if unfinished else cost, reserve)

    def attempt(
        self, body: bytes | None, headers: dict[str, str], reserve: float, retry: bool
    ) -> tuple[str, float]:
        """Send the request once, and forward the response.

        Returns what happened and what it cost: "done" once a response has
        been forwarded, "failed" if OpenRouter couldn't be reached (nothing is
        sent, so nothing is billed), or, when `retry` is set, "retry" for a
        stream whose first event is a retryable error, of which only comments were
        forwarded, or for a 408, 429 or 5xx status. pi has a stream's headers
        after a "retry", whichever it was.
        """
        conn = http.client.HTTPSConnection(
            UPSTREAM, timeout=900, context=ssl.create_default_context()
        )
        try:
            try:
                # Nothing is sent, so nothing is billed, until this succeeds.
                conn.connect()
            except OSError as e:
                self.log_error("couldn't connect upstream: %s", e)
                if self.responded:
                    self.end_with_error(502, "couldn't reach OpenRouter")
                else:
                    self.send_error(502, "couldn't reach OpenRouter")
                return "failed", 0.0
            conn.request(self.command, self.target(), body=body, headers=headers)
            resp = conn.getresponse()
            stream = resp.status == 200 and (resp.getheader("Content-Type") or "").startswith(
                "text/event-stream"
            )
            if retry and is_transient(resp.status):
                message = error_message(resp.read(), resp.reason)[:LOGGED_ERROR_CHARS]
                self.log_message("OpenRouter error: %d %s", resp.status, message)
                if not self.responded:
                    self.start_stream()
                return "retry", 0.0
            if self.responded and not stream:
                # pi has a stream's headers already, so a retry answered with
                # anything else reaches pi as an error event in that stream.
                data = resp.read()
                self.end_with_error(resp.status, error_message(data, resp.reason))
                cost = self.cost_in(data)
                if not cost and resp.status < 400 and body is not None:
                    # A success that isn't a stream shouldn't happen, because the
                    # first answer was one, but it may have been billed.
                    cost = reserve
                return "done", cost
            if not self.responded:
                self.send_response(resp.status, resp.reason)
                for k, v in resp.getheaders():
                    if k.lower() not in HOP_BY_HOP:
                        self.send_header(k, v)
                # Re-chunk, so streamed (SSE) responses reach pi as they arrive.
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.responded = True
            seen = bytearray()
            # Until a stream's first event, hold back what isn't a whole line,
            # so the first event can be looked at before pi sees it.
            held = bytearray()
            self.content_sent = not stream
            errored = False
            while chunk := resp.read1(65536):
                seen += chunk
                if self.content_sent:
                    self.send_chunk(chunk)
                    continue
                held += chunk
                while not self.content_sent and b"\n" in held:
                    line, _, rest = bytes(held).partition(b"\n")
                    if not line.startswith(b"data:"):
                        self.send_chunk(line + b"\n")
                        held[:] = rest
                        continue
                    errored = is_error(line)
                    if errored and retry and is_retryable(line):
                        event = line[5:].decode(errors="replace").strip()
                        self.log_message("OpenRouter error: %s", event[:LOGGED_ERROR_CHARS])
                        return "retry", self.cost_in(bytes(seen))
                    self.content_sent = True
                    self.send_chunk(bytes(held))
                    held.clear()
            if held:
                self.send_chunk(bytes(held))
            self.end_chunks()
            cost = self.cost_in(bytes(seen))
            if not cost and resp.status < 400 and body is not None and not errored:
                # A completed request that reported no usage may still have
                # been billed. One that failed before any content wasn't.
                cost = reserve
            return "done", cost
        finally:
            conn.close()

    def start_stream(self) -> None:
        """Send pi a stream's headers, so that it can be sent comments before a retry."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.responded = True

    def send_chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def end_chunks(self) -> None:
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    def end_with_error(self, code: int, message: str) -> None:
        """End pi's stream with an error event, as OpenRouter sends one.

        The message starts with the status, as pi's own message for an error
        status does. pi doesn't report an event's code, and the pipeline looks for
        a 402 to tell that the key is out of credit.
        """
        event = {"error": {"code": code, "message": f"{code}: {message}"}}
        self.send_chunk(b"data: " + json.dumps(event).encode() + b"\n\n")
        self.end_chunks()

    def wait(self, seconds: float) -> None:
        """Pause before a retry, sending pi a comment now and then so it keeps waiting."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            time.sleep(min(left, KEEPALIVE_SECONDS))
            self.send_chunk(b": waiting to retry\n\n")

    @staticmethod
    def cost_in(data: bytes) -> float:
        """The cost of a response: plain JSON, or the usage in an SSE stream."""
        cost = 0.0
        # One JSON document, or else a stream: a plain reply can have "data:"
        # in its text, so that alone doesn't make it one.
        try:
            docs = [json.loads(data)]
        except ValueError:
            docs = []
            for line in data.splitlines():
                if line.startswith(b"data:"):
                    with contextlib.suppress(ValueError):
                        docs.append(json.loads(line[5:]))
        for doc in docs:
            usage = doc.get("usage") if isinstance(doc, dict) else None
            if isinstance(usage, dict):
                cost += cost_of(usage)
        return cost

    def charge(self, cost: float, reserve: float) -> None:
        with State.lock:
            State.reserved -= reserve
            State.spent += cost
            spent = State.spent
        if cost:
            self.log_message("cost $%.4f, spent $%.4f of $%.2f", cost, spent, State.budget)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--budget", type=float, required=True)
    parser.add_argument("--models", required=True, help="comma-separated OpenRouter slugs")
    parser.add_argument("--overrides", default="", help="the AGENT_MODELS variable")
    args = parser.parse_args()
    State.key = sys.stdin.readline().strip()
    if not State.key:
        raise SystemExit("no key on standard input")
    State.budget = args.budget
    State.models = frozenset(m.strip() for m in args.models.split(",") if m.strip())
    try:
        State.routing = pins(args.overrides)
    except ValueError as e:
        raise SystemExit(f"AGENT_MODELS: {e}") from None
    # Every model is pinned to a provider: refuse one that isn't.
    if unpinned := sorted(State.models - State.routing.keys()):
        raise SystemExit(f"no provider pin for {', '.join(unpinned)}")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
