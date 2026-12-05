# Measuring rules against the hyrum cache

A new or changed rule is reviewed on its true-positive / false-positive rate over the hyrum cache, not just on its unit tests. The numbers only mean something if everyone counts the same way, so count this way.

## The cache

The default location for the cache is `~/.cache/hyrum/charms/<owner>/<repo>/…`, populated by [hyrum](https://github.com/canonical/hyrum). It is a working cache, not a curated corpus: it holds build trees, vendored copies, and the same charm mirrored under more than one owner.

## Enumerating charms

A **charm** is the outermost directory holding a `charmcraft.yaml`, after dropping build and vendor noise, deduplicated by the `name` it declares. This gives a stable count.

- **Not a bundle.** A `charmcraft.yaml` with `type: bundle` is a bundle. A `bundle.yaml` on its own isn't, because some charms keep one at their root for their own tests. Drop bundles before picking the outermost directory, or a bundle at a repository root (`kfp-operators`, `istio-operators`, `argo-operators`, …) hides every charm below it.
- **Outermost.** A charm's own build tree can contain other charms (`.tox/`, test fixtures, cookiecutter templates). Counting every `charmcraft.yaml` in the cache gives ~1970 rather than ~665.
- **Excluding noise.** Skip any path containing `.tox`, `/tests/`, `/.template/`, `cookiecutter`, `/node_modules/`, `/.venv/`, `/build/`.
- **Deduplicated by name.** `git.launchpad.net/charm-kubernetes-worker` and `charmed-kubernetes/charm-kubernetes-worker` are one charm.

Monorepo layouts (`repo/charms/*`, `repo/charm/`, `repo/kubernetes/`, `repo/machine/`) are each their own charm, and the outermost rule picks them up without needing to be listed.

```python
import pathlib, yaml

ROOT = pathlib.Path.home() / ".cache/hyrum/charms"
NOISE = (".tox", "/tests/", "/.template/", "cookiecutter", "/node_modules/", "/.venv/", "/build/")


def charm_dirs():
    """Yield one directory per distinct charm in the cache."""
    found = sorted(
        p.parent
        for p in ROOT.rglob("charmcraft.yaml")
        if not any(n in "/" + str(p.parent.relative_to(ROOT)) for n in NOISE)
        and not _is_bundle(p.parent)
    )
    outermost = [d for d in found if not any(o in d.parents for o in found)]
    seen: set[str] = set()
    for d in outermost:
        name = _declared_name(d)
        if name is None or name in seen:
            continue
        seen.add(name)
        yield d


def _is_bundle(d: pathlib.Path) -> bool:
    try:
        data = yaml.safe_load((d / "charmcraft.yaml").read_text()) or {}
    except (OSError, yaml.YAMLError):
        data = {}
    return isinstance(data, dict) and data.get("type") == "bundle"


def _declared_name(d: pathlib.Path) -> str | None:
    for filename in ("charmcraft.yaml", "metadata.yaml"):
        path = d / filename
        if not path.is_file():
            continue
        try:
            data = yaml.safe_load(path.read_text()) or {}
        except yaml.YAMLError:
            continue
        if isinstance(data, dict) and isinstance(data.get("name"), str):
            return data["name"]
    return None
```

## Running the rule

```python
import sys

sys.path.insert(0, "src")
from charmlint._linter import lint

for charm in charm_dirs():
    for diag in lint(charm):
        if diag.rule_id in {"MY-001"}:
            ...  # collect charm, message, path, line
```

`lint` raises nothing for a broken charm: an unreadable file becomes a `FATAL` diagnostic in the report. Count those separately — they are neither true nor false positives, and they are usually pre-existing.

Run the measurement on the newest Python release. `ast` parses with the grammar of the interpreter that runs it, so a charm that uses newer syntax is a `FATAL` on an older Python. For example, a charm using 3.14's unparenthesised `except A, B:` can't be parsed on 3.12. Those `FATAL`s are still real for anyone running charmlint on the oldest supported Python, and a run on the newest release doesn't count them.

## Reporting

Two numbers matter, and they answer different questions.

- **The absolute table** — TP / FP / UNK per rule, and the FP rate. Every finding is verified against the source file by a re-parse written separately from the rule, so a bug in the rule cannot validate itself. Beware the obvious trap: `ops.interface_aws` normalises to `ops-interface-aws`, so a verifier matching on `startswith("ops")` will disagree with a correct rule.
- **The delta against main** — for changed rules, run the same script against the latest main revision, and diff the findings by `(charm, rule_id)`. This is what shows a guard removed exactly the false positives it was meant to and nothing else.

For new rules, there will be no findings on main, so only report the first. For changed rules, quote both.
