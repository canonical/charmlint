"""Follow links, for the rules that need the network.

Only a rule with ``needs_network`` set gets a :class:`LinkChecker`, as
``context.links``, and only when the user has turned the network on.

This is stdlib-only by design, and is imported only when it's needed,
because ``urllib.request`` would slow down every run.
"""

import concurrent.futures
import dataclasses
import http.client
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable

from . import __version__

_PERMANENT = frozenset({301, 308})
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_MISSING = frozenset({404, 410})
_TEMPORARY = frozenset({408, 425, 429, 500, 502, 503, 504})
_MAX_HOPS = 10


@dataclasses.dataclass(frozen=True)
class Link:
    """Where a URL leads.

    ``hops`` has each URL and the status it returned, starting with the
    original. A status of ``None`` means there was no usable answer: a
    timeout, a name that didn't resolve, a server asking us to wait, or a URL
    that wasn't requested, because it isn't HTTP or there were too many
    redirects.
    """

    hops: tuple[tuple[str, int | None], ...]

    @property
    def final_url(self) -> str:
        """The last URL in ``hops``, which may not have been requested."""
        return self.hops[-1][0]

    @property
    def missing(self) -> bool | None:
        """Whether the link leads nowhere, or ``None`` if that isn't known.

        Only a 404 or 410 counts as missing. Any other failure may be
        temporary, or the server refusing an automated request.
        """
        status = self.hops[-1][1]
        if status in _MISSING:
            return True
        if status is not None and 200 <= status < 300:
            return False
        return None

    @property
    def moved_to(self) -> str | None:
        """The URL that the original has permanently moved to, if it has.

        This stops at the first redirect that isn't permanent. It's where
        the link goes now, which may not be a page about the same thing.
        It's ``None`` if the redirects didn't end in an answer, such as in a
        loop.
        """
        if self.hops[-1][1] is None:
            return None
        target = None
        for (_, status), (following, _) in zip(self.hops, self.hops[1:], strict=False):
            if status not in _PERMANENT:
                break
            target = following
        return target


class LinkChecker:
    """Follows links, requesting each URL at most once in a run."""

    def __init__(
        self, *, timeout: float = 10, retry_delays: tuple[float, ...] = (1, 3), jobs: int = 8
    ):
        self._timeout = timeout
        self._retry_delays = retry_delays
        self._jobs = jobs
        self._opener = urllib.request.build_opener(_NoRedirect)
        self._lock = threading.Lock()
        self._pending: dict[str, concurrent.futures.Future[tuple[int | None, str | None]]] = {}

    def check(self, urls: Iterable[str]) -> dict[str, Link]:
        """Follow each of *urls*, several at a time, and return them by URL."""
        unique = list(dict.fromkeys(urls))
        with concurrent.futures.ThreadPoolExecutor(self._jobs) as pool:
            return dict(zip(unique, pool.map(self._follow, unique), strict=True))

    def _follow(self, url: str) -> Link:
        hops: list[tuple[str, int | None]] = []
        while len(hops) < _MAX_HOPS:
            status, location = self._request_once(url)
            hops.append((url, status))
            if status not in _REDIRECTS or location is None:
                return Link(tuple(hops))
            fragment = urllib.parse.urldefrag(url).fragment
            if fragment and not urllib.parse.urldefrag(location).fragment:
                # A browser keeps the fragment when the redirect doesn't give
                # one of its own (RFC 9110, section 10.2.2).
                location = f"{location}#{fragment}"
            url = location
        # Most likely a loop, so there is no final answer.
        hops.append((url, None))
        return Link(tuple(hops))

    def _request_once(self, url: str) -> tuple[int | None, str | None]:
        """Return the status and redirect target for *url*, from an earlier request if any."""
        # A server never sees the fragment, so it doesn't make a different request.
        url = urllib.parse.urldefrag(url).url
        with self._lock:
            future = self._pending.get(url)
            first = future is None
            if future is None:
                future = self._pending[url] = concurrent.futures.Future()
        if first:
            try:
                future.set_result(self._request_with_retries(url))
            except BaseException as exc:
                # Otherwise another thread would wait for this forever.
                future.set_exception(exc)
                raise
        return future.result()

    def _request_with_retries(self, url: str) -> tuple[int | None, str | None]:
        method = "HEAD"
        for delay in (*self._retry_delays, None):
            status, location = self._request(url, method)
            if method == "HEAD" and (status is None or (status >= 400 and status != 429)):
                # Some servers don't support HEAD, and not all say so with a 405:
                # some time out, or give a server error. A 429 is about us, not
                # the method, so another request straight away wouldn't help.
                # Any retry also uses GET, so that a dead link doesn't wait for
                # two timeouts each time.
                method = "GET"
                status, location = self._request(url, method)
            if status is not None and status not in _TEMPORARY:
                return status, location
            if delay is not None:
                time.sleep(delay)
        return None, None

    def _request(self, url: str, method: str) -> tuple[int | None, str | None]:
        try:
            # Checked here because a redirect can lead to any scheme, such as file.
            if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
                return None, None
            request = urllib.request.Request(  # ruff: ignore[suspicious-url-open-usage]
                url, method=method, headers={"User-Agent": f"charmlint/{__version__}"}
            )
            with self._opener.open(request, timeout=self._timeout) as response:
                return response.status, None
        except urllib.error.HTTPError as exc:
            with exc:
                location = exc.headers.get("Location")
                return exc.code, urllib.parse.urljoin(url, location) if location else None
        except (OSError, http.client.HTTPException, ValueError):
            # ValueError is a URL that can't be requested, such as one with a bad port.
            return None, None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Reports a redirect as an HTTPError rather than following it."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None
