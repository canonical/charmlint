"""Turning a docs site's llms.txt into the pages it lists."""

from __future__ import annotations

import io
import urllib.request

import pytest
import reference_pages


@pytest.mark.parametrize(
    ("path", "page"),
    [
        ("index.html.md", ""),
        ("howto/manage-secrets/index.html.md", "howto/manage-secrets/"),
        ("index.md", ""),
        ("reference/hook.md", "reference/hook/"),
        ("reference/", "reference/"),
    ],
)
def test_page(path: str, page: str) -> None:
    assert reference_pages.page(path) == page


def test_pages_maps_versioned_links_to_the_site() -> None:
    text = """# Charmcraft

- [Platforms](https://canonical.com/juju/docs/charmcraft/4.5/reference/platforms/index.html.md): x
- [Hook](https://documentation.ubuntu.com/juju/4.0/reference/hook.md): not this site
- [Full](https://canonical.com/juju/docs/charmcraft/4.5/llms-full.txt): not a page
"""
    assert reference_pages.pages(
        "https://canonical.com/juju/docs/charmcraft/stable/",
        r"https://canonical.com/juju/docs/charmcraft/[^/]+/",
        text,
    ) == {"https://canonical.com/juju/docs/charmcraft/stable/reference/platforms/"}


def test_charmcrafts_staging_links_map_to_the_site() -> None:
    site, prefix = next(s for s in reference_pages.SITES if "charmcraft" in s[0])
    host = "https://canonical-charmcraft-staging.readthedocs-hosted.com"
    text = f"- [Platforms]({host}/4/reference/platforms/index.html.md): x"
    assert reference_pages.pages(site, prefix, text) == {site + "reference/platforms/"}


def test_a_site_with_no_pages_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    text = b"- [Pebble](https://moved.example/pebble/how-to/x.md): x"
    # BytesIO is its own context manager, as a response is.
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: io.BytesIO(text))
    reference_pages.main()
    out, err = capsys.readouterr()
    assert not out
    assert "https://ubuntu.com/docs/pebble/llms.txt: no pages listed on this site" in err


def test_a_site_that_fails_doesnt_lose_the_others(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Reply(io.BytesIO):
        def __enter__(self) -> Reply:
            return self

    def urlopen(url: str, timeout: float) -> Reply:
        if url.startswith("https://canonical.com/juju/docs/jubilant/"):
            raise ValueError("not what an llms.txt looks like")
        return Reply(b"- [Pebble](https://ubuntu.com/docs/pebble/how-to/x.md): x")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    reference_pages.main()
    out, err = capsys.readouterr()
    assert out.split() == ["https://ubuntu.com/docs/pebble/how-to/x/"]
    assert "jubilant/llms.txt: not what an llms.txt looks like" in err
