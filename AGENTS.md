# AGENTS.md

## What this repo is

`charmlint` is a linter for [Juju](https://canonical.com/juju) charms — rules check charm source code against Canonical's charm best practices (observability, security, testing, metadata, configuration). It is model-agnostic: nothing in it should depend on, or assume, a particular AI assistant or model (Claude Code, Copilot, OpenAI, …). It complements general-purpose tools like ruff and pyright rather than replacing them: a rule belongs here only if it needs knowledge of charms, Juju, or Canonical practice. If a generic Python linter or type checker could catch it, it doesn't belong in charmlint.

## Dev setup

```bash
uv sync
```

The `dev` [Workshop](https://ubuntu.com/workshop) in `.workshop/` has the same tooling in a container. Its actions run the `make` targets of the same names, such as `workshop run dev lint`, and `test` passes extra arguments through to `pytest`. `workshop run dev charmlint` lints the charm mounted at `~/charms` with this checkout. See [CONTRIBUTING.md](CONTRIBUTING.md#develop-in-a-workshop).

## Tests

```bash
make test
```

Tests that need the network (the reference-URL checks) are deselected by default; run them with `make test-network`.

## Lint

```bash
make lint      # everything CI's lint job checks; `make help` lists the targets
make format    # apply safe lint fixes, then format
```

`pre-commit` runs the same `make` targets (config in `.pre-commit-config.yaml`); tool versions live in `pyproject.toml`'s `dev` dependency group.

## Rule reference

`docs/reference/rules.md` is generated from the rule registry — its ID, name, default severity, description, reference URL and class docstring. Run `make rules-doc` after adding or changing a rule; CI fails if the page is stale. Never hand-edit the page: a rule's docstring is the text that appears on it, so improve it there.

## Corpus measurements

A new or changed rule needs a TP/FP table over the hyrum cache (`~/.cache/hyrum/charms`) before review. Enumerate charms and report results as described in [CONTRIBUTING.md](CONTRIBUTING.md#measure-a-rule-over-the-corpus) — the cache contains build trees and mirrored repos, so an ad-hoc `rglob` gives a different denominator every time (~1970 directories vs 655 charms).

Label a finding by whether the reason for the rule holds in that charm, not by whether the code matches what the rule was written to find: a finding can match the pattern exactly and still be a false positive. For example, STATUS-001 exists because a handler observed only for a non-repeating event such as `install` never runs again, so `BlockedStatus` set there can't clear. The rule skips a handler that is also observed for `config-changed`, but it only sees the observe calls in the module that defines the handler. If `src/base.py` observes `install` for `_on_setup` and `charm.py` also observes `config_changed` for it, STATUS-001 reports `_on_setup`, and the code in `src/base.py` does match what the rule looks for. Label it a false positive anyway: `config-changed` runs the handler again, so the reason for the rule doesn't hold. The rule isn't wrong to report it; the label is what records that this finding doesn't matter.

## Conventions

- Commits and PR titles follow [Conventional Commits](https://www.conventionalcommits.org/); PR-title types enforced by `.github/workflows/validate-pr-title.yaml` (see [CONTRIBUTING.md](CONTRIBUTING.md#pull-requests) for the list).
- Rule IDs follow `CATEGORY-###` (`SECURITY-001`, `METADATA-003`) — see [docs/reference/id-scheme.md](docs/reference/id-scheme.md) for the category catalogue.
- Runtime dependencies are kept minimal (PyYAML only); the `_pypi_attest.py` helper is stdlib-only by design.

## Writing a rule

- Cover every way charms write the problem. Before writing the matcher, search the hyrum cache for the problem and its variants: a keyword argument as well as a dict key, the `ops` enum as well as the string, a constructor such as `CheckDict(...)` as well as a literal. `_ast.call_target()` and `_ast.Imports` already resolve calls through imports and aliases, and `_ast.keyword()` finds a keyword argument. Only leave a variant for later if it needs a change outside the rule modules, `_ast.py`, `_yaml.py` and `_toml.py`, or another issue covers it. Say which in the PR.
- Get nodes from `module.walk()`, or `module.walk_in()` for one class or function, rather than `ast.walk()`. They read an index that all the rules share, where `ast.walk()` visits the whole tree again. `ast.walk()` is fine for a single expression, which `walk_in()` can't take. If the rule is looking for particular names, check `module.mentions()` first to skip the modules that don't have them.
- Only `src/` and the libraries the charm publishes are certain to parse. A test or vendored library with a syntax error has no nodes, so a rule that reports something missing from one has to check `module.syntax_error` first.
- Find the existing rule closest in shape and keep the new rule about its size, using its code and tests as the measure. Write a positive and a negative test for each case the docstring names, not one per spelling of it.
- Report a finding on the line a suppression comment for it would go on. For YAML, that is the `line` of the most specific node at fault, such as the list element that is wrong rather than the key that holds the list. `_yaml.load()` already records it.

### Module layout

Rule modules are read far more often in review than they are written, so lay one out top-down and let the reader follow the call graph without scrolling back:

- Rule classes first, in rule-ID order.
- Then the helpers, in the order they are first called: a helper is defined below its caller, and two helpers appear in the order the caller reaches them.
- A helper used by one rule module stays private to it. A concern shared across rule modules belongs in `_ast.py`, `_yaml.py` or `_toml.py` instead — check there before writing a new walker or parser.

## What a rule may look at

A lint should give the same answer for the same charm, so keep what a rule reads close to the charm:

- The charm directory, and upwards to the root of the git repository that holds it (a monorepo's shared docs or rocks), but no further. Outside a repository, only the charm directory.
- git, for tracked state that ends up in the packed charm, such as a file's recorded mode. Fall back to the filesystem when there's no repository or no `git`.
- Never the network, and nothing outside the repository.

## Security

See [SECURITY.md](SECURITY.md).
