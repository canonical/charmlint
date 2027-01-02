## 0.6.0: GitHub output formats and new rules

This release lets charmlint report its findings straight into GitHub, as annotations on a pull request or as code scanning alerts. It also adds rules for storage definitions, override scripts, event observers, Juju secrets and integration tests. The documentation is now published at [canonical.com/juju/docs/charmlint](https://canonical.com/juju/docs/charmlint/).

### Findings in GitHub

Use `--format github` to have each finding show up as an annotation on the pull request diff:

```
$ charmlint --format github .
::error file=src/charm.py,line=12,title=charmlint (SECURITY-001)::…
```

Info findings become notices. A clean run prints nothing.

Use `--format sarif` to get a Static Analysis Results Interchange Format (SARIF) 2.1.0 log, and upload it with `github/codeql-action/upload-sarif`:

```
charmlint --format sarif . > charmlint.sarif
```

Each format suits a different case. GitHub shows only 10 error and 10 warning annotations per step. Code scanning keeps every finding and tracks it over time. However, it needs the `security-events: write` permission, and GitHub Advanced Security on private repositories.

In both formats, paths are relative to the repository root, not to the directory you lint. For example, `charmlint charms/foo` reports `charms/foo/src/charm.py`. The root is `$GITHUB_WORKSPACE` when that is set, so a step with a `working-directory` still points at the right file.

### New checks

Several of the new rules catch problems that would otherwise only appear at `charmcraft pack` or `juju deploy`.

`charmcraft pack` does not check the `storage` block. [CHARMCRAFT-012](https://canonical.com/juju/docs/charmlint/reference/rules/#charmcraft-012-invalid-storage) (`invalid-storage`) is now an error for any storage definition that Juju refuses, including `shared: true`. Juju has never implemented shared storage. [CHARMCRAFT-014](https://canonical.com/juju/docs/charmlint/reference/rules/#charmcraft-014-unknown-storage-field) (`unknown-storage-field`) is a warning for keys that Juju silently ignores. For example, a charm with `directory:` deploys, but its storage is not mounted where the charm expects.

[CHARMCRAFT-011](https://canonical.com/juju/docs/charmlint/reference/rules/#charmcraft-011-snapcraft-in-override) (`snapcraft-in-override`) is an error for `snapcraftctl` or `$SNAPCRAFT_*` in a part's override scripts. The fix hint gives the `craftctl` and `$CRAFT_*` spellings.

[CHARMCRAFT-003](https://canonical.com/juju/docs/charmlint/reference/rules/#charmcraft-003-dispatch-entrypoint-issues) now also checks charms that do not have a hand-written `dispatch`. It works out what the `dispatch` that charmcraft generates will run. For a `charm` plugin part, the entrypoint (`src/charm.py` by default) has to exist and be executable.

[FEATURES-008](https://canonical.com/juju/docs/charmlint/reference/rules/#features-008-charm-observes-no-events) (`charm-observes-no-events`) is a warning for a charm class that never calls `framework.observe`.

[FEATURES-009](https://canonical.com/juju/docs/charmlint/reference/rules/#features-009-no-assumes-k8s-api) (`no-assumes-k8s-api`) warns when a charm declares `containers` but not `assumes: k8s-api`.

[JUJU-001](https://canonical.com/juju/docs/charmlint/reference/rules/#juju-001-no-secret-changed-observer) (`no-secret-changed-observer`) warns when a charm reads Juju secrets but never observes `secret-changed`.

[TESTING-005](https://canonical.com/juju/docs/charmlint/reference/rules/#testing-005-no-day-two-integration-tests) (`no-day-two-integration-tests`) warns when an integration suite never exercises a day-two operation: scaling, removing, refreshing or running an action.
