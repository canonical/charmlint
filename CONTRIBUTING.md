We welcome contributions to this project!

Before working on changes, please consider [opening an issue](https://github.com/canonical/charmlint/issues) explaining your use case. If you would like to chat with us about your use cases or proposed implementation, you can reach us on [Matrix](https://matrix.to/#/#charmhub-charmdev:ubuntu.com) or [Discourse](https://discourse.charmhub.io/).

All contributors must sign the [Canonical contributor licence agreement](https://ubuntu.com/legal/contributors), which grants Canonical permission to use the contributions. You retain copyright ownership of your contributions (no copyright assignment).

# Development

Set up a dev environment and run the tests with [uv](https://docs.astral.sh/uv/):

```bash
uv sync
make test
```

Tests that need the network (the reference-URL checks) are deselected by default; run them with `make test-network`.

Lint, format, and type-check:

```bash
make lint      # everything CI's lint job checks; `make help` lists the targets
make format    # apply safe lint fixes, then format
```

`pre-commit` runs the same checks (config in `.pre-commit-config.yaml`).

A new or changed rule needs measurements over the charm corpus before review - see [Measure a rule over the corpus](#measure-a-rule-over-the-corpus).

[docs/reference/rules.md](docs/reference/rules.md) is generated from the rule registry (CI fails if it's stale). After adding or changing a rule, regenerate it with `make rules-doc`. Don't edit the page by hand; improve the rule docstrings instead.

The documentation site is built with [Sphinx Stack](https://github.com/canonical/sphinx-stack). To build it locally, run `make docs`, which also regenerates the rules page. The other checks, such as `make spelling`, `make linkcheck`, and `make linkcheck-diff`, run from the `docs` directory.

`make linkcheck-diff` is an extension to Sphinx Stack's link checker. When you're working on a branch, `linkcheck-diff` checks only the links that changed on that branch. To use `linkcheck-diff` in a fork, your clone must have a remote that points at upstream; add one using `git remote add upstream https://github.com/canonical/charmlint`.

# Develop in a workshop

[Workshop](https://ubuntu.com/workshop) definitions live in `.workshop/`. The `dev` workshop is a container with `uv`, `make`, charmlint's development dependencies, and the [Pi](https://pi.dev) coding agent, so you don't need to install any of them on the host:

```bash
sudo snap install workshop --classic  # If you don't have it already.
workshop launch dev
workshop run dev lint
```

The `format`, `lint`, `test`, `rules-doc`, `rules-doc-check`, and `docs` actions run the `make` targets with the same names. `test` passes any extra arguments to `pytest` through the Makefile's `PYTEST_ARGS`, so `workshop run dev test -k test_cli` runs only the tests that match. A workshop run with extra arguments doesn't enforce the coverage floor, because a filtered run can't reach it. An argument that contains whitespace won't survive, because the `make` recipe expands `PYTEST_ARGS` unquoted. The workshop keeps its virtual environments outside the project directory, so it doesn't share or overwrite the `.venv` or `docs/.venv` on your host. The `docs` action writes the built site to `docs/_build` in the project, so you can open it on your host.

The `pi` action runs Pi in the workshop. Pi's settings and credentials are kept in a mount at `/home/workshop/.pi`, so they survive `workshop refresh`.

The `charmlint` action runs charmlint from your checkout against the charms in `~/charms` in the workshop. That directory is a read-only mount, and it starts out empty. To lint a charm on your host, stop the workshop and point the mount at the charm:

```bash
workshop stop dev
workshop remount dev/tools:charms ~/code/my-charm
workshop start dev
workshop run dev charmlint
```

Arguments go through to charmlint, and it resolves relative paths against `~/charms` inside the workshop, not on your host. That includes `--config`, so to use a config file from your checkout rather than one in the mounted charms, give its path under `/project`, where the workshop mounts the project directory. If you mount a directory of charms, name the charm to lint. For example, with the hyrum cache (`~/.cache/hyrum/charms`) mounted, run `workshop run dev charmlint canonical/some-operator`.

# Project status

charmlint is early work, and the implementation is subject to change (and probably will change). Please don't treat anything under `src/` as settled, or build on it expecting the internals to stay where they are.

What we're trying to get right at the moment is the set of rules. That's where the care goes: what each rule is for, what it does and doesn't match, and the tests that pin that behaviour down. The tests themselves might change shape later - we'd like them to be less Python-specific, since charmlint is meant to work with any AI model or coding agent, not just one - so it's not worth over-investing in the current fixtures.

The code is almost entirely agent-generated, and that's likely to continue for a while yet.

# Review

Review still matters, but the weight isn't spread evenly.

Most of the attention belongs on the rule itself:

* Is this a good thing to have a rule about at all? A rule that's noisy, or that encodes a personal preference rather than a practice we'd defend, costs more than it's worth.
* Does it need to know about charms? charmlint complements general-purpose tools like ruff and pyright rather than replacing them - if a generic Python linter or type checker could catch it, it belongs there instead.
* What does it match, and (more importantly) what does it not match? A false positive is worse than a gap.
* Do the tests actually capture that? A test that only exercises the case the rule was written for isn't telling us much.

The implementation gets a lighter pass. We're more lenient about "agent-isms" here than in the other Charm Tech repos: if the code is more verbose or more defensive than a person would have written it, and it's correct and readable, that's ok. That's not a license to let quality slide - we still want code we'd be happy to maintain, and unnecessary comments (especially ones referring to history) should still go. But if you find yourself choosing, spend the time on the rule rather than on the style of the code implementing it.

# Rules

We take rule and engine work in order of value. Roughly, the value of a rule is the number of charms that have the defect, times how bad the defect is, divided by the risk of false positives. Two kinds of work jump the queue:

* False positives in rules that already ship. A false positive is worse than a gap, and a rule that's already in the default `select` is costing trust today.
* Engine work that several queued rules are blocked on - anything that would otherwise be re-implemented in each rule, or retrofitted into every rule written before it.

A rule that prescribes a feature rather than finding a defect, or that would fire on a large fraction of charms by design, needs a decision on scope (in its issue) before it's worth writing.

For a rule PR:

* One rule (or one group of rules that share a factory) per PR. Helpers that several rules share land in their own PR first.
* Rule IDs are `CATEGORY-###`, as described in [docs/reference/id-scheme.md](docs/reference/id-scheme.md). A number in an older issue's title (`CORR008`, say) isn't reserved: the ID is assigned when the rule is written.
* Include the rule's tests, the `_rules/__init__.py` import if it adds a module, and the regenerated `docs/reference/rules.md`.
* Put the corpus measurements in the PR description, counted as [Measure a rule over the corpus](#measure-a-rule-over-the-corpus) describes. If the false-positive rate isn't close to zero, tighten the rule and measure again.

## Measure a rule over the corpus

A new or changed rule is reviewed on its true-positive / false-positive rate over the charms in the [hyrum](https://github.com/canonical/hyrum) cache (`~/.cache/hyrum/charms` by default), not just on its unit tests. The cache isn't a curated corpus: it holds build trees, vendored copies, and the same charm mirrored under more than one owner. The numbers only mean something if everyone counts the same way, so use `make corpus`, which runs every rule in your working tree over the cache:

```bash
make corpus                                   # writes corpus-findings.jsonl
make corpus CORPUS_ARGS="--limit 20"          # a quick smoke test
```

A charm is the outermost directory holding a `charmcraft.yaml`, ignoring build and vendor noise (`.tox`, `tests/`, Cookiecutter templates, and so on), and deduplicated by the `name` it declares. That gives around 650 charms; counting every `charmcraft.yaml` in the cache gives around 1970. The enumeration is `charm_dirs()` in `tools/corpus_run.py`.

Each line of the output is one finding: `charm`, `name`, `rule_id`, `severity`, `path`, `line` and `message`. Filter it to the rule you're measuring (`jq 'select(.rule_id == "MY-001")'`) and check each finding against the charm's source. A `FATAL` finding is a file charmlint couldn't read: count those separately, as they're neither true nor false positives, and they're usually not caused by your change.

`make corpus` runs on the newest Python release, because `ast` parses with the grammar of the interpreter running it. A charm that uses newer syntax (3.14's unparenthesised `except A, B:`, say) is a `FATAL` on an older Python. Those are still real for anyone running charmlint on the oldest supported Python, but they aren't what the measurement is for.

Report two things in the PR description:

- **The absolute table**: TP / FP / UNK per rule, and the FP rate. Verify each finding against the source with a check written separately from the rule, so that a bug in the rule can't validate itself. Beware the obvious trap: `ops.interface_aws` normalises to `ops-interface-aws`, so a verifier matching on `startswith("ops")` will disagree with a correct rule.
- **The delta against main**, for a changed rule: run `make corpus` again against main (`git worktree add ../charmlint-main upstream/main`, then `make corpus CORPUS_CHECKOUT=../charmlint-main CORPUS_OUT=main-findings.jsonl`), and compare the two by `(charm, rule_id)`. That shows whether a guard removed exactly the false positives it was meant to, and nothing else.

A new rule has no findings on main, so report only the table.

# AI

You're welcome to submit pull requests that are partly or entirely generated using generative AI tools. However, you must review the code yourself before moving the PR out of draft -- by submitting the PR, you are claiming personal responsibility for its quality and suitability. If you are not capable of reviewing the PR, please do not submit it (maybe you'd like to open an issue instead). PRs that are clearly (co-)authored by tools will be closed without review unless there is a human author that claims responsibility for the PR.

The project's own agent opens draft PRs as `prints-charming-bot` for issues a maintainer has approved, as [.github/agent/README.md](.github/agent/README.md) describes. The maintainer who reviews one and takes it out of draft is the human author who claims responsibility for it.

Please do not use tools (such as GitHub Copilot) to provide PR reviews. The Charm Tech team also has access to these tools, and will use them when appropriate.

# Pull requests

Changes are proposed as [pull requests on GitHub](https://github.com/canonical/charmlint/pulls).

- Work on a branch in your own fork.
- Sequence your commits logically if possible. But don't worry too much -- we'll squash to `main` after review.
- Don't force-push after review has started.
- Follow [conventional commit style](https://www.conventionalcommits.org/en/) for the PR title (not required for individual commits).

The allowed PR-title types — enforced by `.github/workflows/validate-pr-title.yaml` — are:

`chore`, `ci`, `docs`, `feat`, `fix`, `perf`, `refactor`, `revert`, `test`

Examples:

- feat: add support for X
- fix!: correct the type hinting for config data
- docs: clarify how to use Y
- ci: tighten the publish workflow

If a `feat` adds or changes a rule, put the rule's ID in the title, such as "feat: add JUJU-001 (no-secret-changed-observer)". The changelog lists those under their own heading.

The title becomes a line in the changelog. If nobody can use the change yet, such as the groundwork for a later feature, add a line to the PR description that says only `Changelog: none`, and the change is left out. The release PR's description lists the changes that were left out, so that a reviewer can check them.

We consider this project too small to use scopes, so we don't use them.

## Branch updates

Before you ask for review, please rebase your branch onto `main` so that your changes will merge cleanly.

If you need to bring in the latest changes from `main` after the review has started, please use a merge commit.

# Releasing

Two workflows make a release, and you decide twice: once when you review the version-bump PR, and once when you publish the draft release. Nothing reaches PyPI until you publish the draft, so an abandoned attempt costs at most a branch and a draft to delete. Releases only come from `main`.

## 1. Propose the release

Run the ["Propose a release"](https://github.com/canonical/charmlint/actions/workflows/propose-release.yaml) workflow from `main`. A run from any other branch stops with an error. It takes two inputs:

- `version`: leave this empty for an ordinary release. The workflow counts from the last `v*` tag and reads the conventional commits since then: a `feat` or a breaking change makes it a minor release, and anything else makes it a patch release. That's close to [docs/explanation/versioning.md](docs/explanation/versioning.md), but not the same: a `fix` that makes a rule report more is a minor release there, and a `feat` that only adds a CLI flag is a patch release. When the commits make it a patch release, the PR's description and the run summary list the fixes to charmlint itself (anything under `src/charmlint`), so that you can check them. Fill this in when the commits won't give the right answer, or for a pre-release such as `0.3.0rc1`. What you type is used as it stands.
- `dry_run`: do everything except push the branch and open the PR. The proposed version, the changelog entry and the drafted notes go in the run summary.

The workflow writes the [CHANGES.md](CHANGES.md) entry, updates the version in `pyproject.toml` and `uv.lock`, drafts the release title and notes, and opens a draft PR from a `release-prep-X.Y.Z` branch. The PR's description lists the next steps, with the PR's number ready for the next workflow.

The PR is a draft so that you can tidy it up before asking anyone else to look: resolve the **Unsure:** notes the model left, cut anything a reader doesn't need, and fix the changelog entry if it needs it. Then mark it ready for review and ask for one.

Review both halves of it:

- The diff: the version and the changelog entry. If a commit message needs adjusting in the changelog, edit `CHANGES.md` in this PR: the draft release copies this version's section from there.
- The release title and notes, which are in the PR description under the "Release title" and "Release notes" headings. Edit them there, and keep the hidden `<!-- release-title:start -->`/`<!-- release-notes:start -->` markers (and their `end` partners): that's where the next workflow reads them from. Write only the summary for the title, since the version is added for you. Everything outside the markers is for reviewers and goes no further.

The PR is opened with the workflow's own token, so GitHub won't start the usual checks on it. Close and reopen the PR to get them to run, then merge it once they pass.

## 2. Create the draft release

Once the PR is merged, run the ["Create the draft release"](https://github.com/canonical/charmlint/actions/workflows/create-draft-release.yaml) workflow with the PR's number. It checks that the PR was merged into `main` and changed the version in `pyproject.toml`, then creates a **draft** release on the merge commit, titled with the version and your summary. The body is the notes from the PR description, then this version's section of `CHANGES.md`, an "All commits" link, and a line thanking any contributors from outside the team. A version with an `a`, `b` or `rc` in it is marked as a pre-release.

Nothing is published and the tag doesn't exist yet. Edit the draft if you need to.

## 3. Publish the draft

Publishing the draft creates the `vX.Y.Z` tag, which starts `.github/workflows/publish.yaml`. That publishes to [PyPI](https://pypi.org/project/charmlint/) with Trusted Publishing, and attests the build and its SBOM. It stops before building if the tag doesn't match the version in `pyproject.toml`. If that happens, don't move the tag (the tag ruleset won't let you anyway). Delete the release, and release the next patch version instead.

To try the publish workflow out without releasing anything, run it manually from the Actions tab. A manual run publishes a `.devN` build to TestPyPI instead.

## Settings a repository admin has to change

Two things live in the repository settings, so no PR can add them:

- "Allow GitHub Actions to create and approve pull requests", under Actions > General > Workflow permissions. Without it, "Propose a release" fails when it opens the PR.
- An environment called `release-notes`, holding an `OPENROUTER_API_KEY` secret and an `OPENROUTER_MODEL` variable. Without them, "Propose a release" puts a placeholder where the notes would go and carries on, and you write the notes yourself in the PR description.
