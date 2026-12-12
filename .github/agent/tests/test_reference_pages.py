"""Turning a docs site's llms.txt into the pages it lists."""

from __future__ import annotations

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
