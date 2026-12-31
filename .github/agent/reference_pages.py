"""List the docs pages a rule's ``reference_url`` may point at.

The agent can't reach the network, so it can't check that a URL it writes
exists. This runs before the network is closed to it, and prints every page
that the docs sites rules link to list in their ``llms.txt``, one per line, for
the pipeline's checks to compare against.

    python3 reference_pages.py > reference-pages.txt
"""

from __future__ import annotations

import re
import sys
import urllib.request

# The docs sites that rules link to, and the prefix their llms.txt links start
# with, which is often a versioned copy of the same pages (the Juju CLI's links
# go to documentation.ubuntu.com/juju/4.0/). Charmcraft's have gone to 4.5/ on
# canonical.com and to 4/ on its staging host, so both are accepted.
SITES = (
    (
        "https://canonical.com/juju/docs/charmcraft/stable/",
        r"https://(?:canonical.com/juju/docs/charmcraft"
        r"|canonical-charmcraft-staging.readthedocs-hosted.com)/[^/]+/",
    ),
    ("https://canonical.com/juju/docs/charmlibs/", r"https://canonical.com/juju/docs/charmlibs/"),
    ("https://canonical.com/juju/docs/jubilant/", r"https://canonical.com/juju/docs/jubilant/"),
    (
        "https://canonical.com/juju/docs/juju-cli/latest/",
        r"https://documentation.ubuntu.com/juju/[^/]+/",
    ),
    ("https://canonical.com/juju/docs/ops/latest/", r"https://canonical.com/juju/docs/ops/[^/]+/"),
    ("https://ubuntu.com/docs/pebble/", r"https://ubuntu.com/docs/pebble/"),
)


def page(path: str) -> str:
    """The page path that an llms.txt link's Markdown source is for."""
    for suffix in ("index.html.md", "index.md"):
        if path == suffix or path.endswith("/" + suffix):
            return path.removesuffix(suffix)
    if path.endswith(".md"):
        return path.removesuffix(".md") + "/"
    return path


def pages(site: str, prefix: str, text: str) -> set[str]:
    """The pages on SITE that an llms.txt links to, as SITE's own URLs."""
    found = set()
    for link in re.findall(r"\]\((https://[^)\s]+)\)", text):
        if match := re.match(prefix, link):
            path = link[match.end() :]
            if not path.endswith(".txt"):
                found.add(site + page(path))
    return found


def main() -> None:
    found: set[str] = set()
    for site, prefix in SITES:
        try:
            # The sites are the https URLs above.
            with urllib.request.urlopen(site + "llms.txt", timeout=30) as r:  # ruff: ignore[S310]
                text = r.read().decode("utf-8", "replace")
            listed = pages(site, prefix, text)
            if not listed:
                # Most likely its links have moved to somewhere PREFIX doesn't match.
                print(f"{site}llms.txt: no pages listed on this site", file=sys.stderr)
            found |= listed
        except Exception as e:  # ruff: ignore[BLE001]
            # The pipeline doesn't check URLs on a site with no pages listed,
            # so one site failing, however it fails, mustn't lose the others.
            print(f"{site}llms.txt: {e}", file=sys.stderr)
    for url in sorted(found):
        print(url)


if __name__ == "__main__":
    main()
