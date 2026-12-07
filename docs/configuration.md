# Configuration

Configure under `[tool.charmlint]` in `pyproject.toml`, or in a standalone `charmlint.toml` / `.charmlint.toml`. Discovery walks up from the charm directory.

```toml
[tool.charmlint]
severity = "warning"  # minimum severity to report
select = ["SECURITY", "METADATA"]
ignore = ["METADATA-002"]

[tool.charmlint.per-rule-severity]
"SECURITY-001" = "error"
```

In a standalone file, drop the `tool.charmlint` prefix: the keys sit at the top level, and the table is `[per-rule-severity]`.

`select`, `ignore`, the keys of `per-rule-severity`, and `--select` / `--ignore` accept these rule spellings:

| Spelling | Example | Means |
|---|---|---|
| Rule ID | `SECURITY-001` | that one rule |
| Rule name | `secret-in-plain-config` | that one rule |
| Category | `SECURITY` | every rule in the category |

A config can mix rule IDs and rule names.

Case is significant. Rule IDs and categories are upper-case, rule names lower-case; `security-001` names nothing.

When `select` and `ignore` in the config disagree, the more specific spelling wins, whichever list it is in: `select = ["secret-in-plain-config"]` with `ignore = ["SECURITY"]` runs that one rule and no other security rule, and `select = ["SECURITY"]` with `ignore = ["SECURITY-001"]` runs every security rule except SECURITY-001.

On the command line, `--select` sets the rules to run, and the config's `select` and `ignore` no longer apply: with `ignore = ["SECURITY-001"]` in the config, `charmlint --select SECURITY-001 .` runs SECURITY-001. `--ignore` adds to `ignore`, and `--select` and `--ignore` together follow the config's rule that the more specific spelling wins: `--select SECURITY --ignore SECURITY-001` runs every security rule except SECURITY-001. A command line that selects and ignores the same rule (`--select X --ignore X`) is an error, as it is in the config file. This is how ruff behaves.

## Suppressing findings inline

Individual findings can be silenced with ruff-style suppression comments in the file the finding is in: a charm's YAML, Python and TOML files, its pip requirements files (`.txt` or `.in`), and `tox.ini`. A finding in any other file can only be turned off with `ignore` in the configuration. Codes inside a directive are the same three spellings as `select` and `ignore` accept — rule ID, rule name, or category.

`# charmlint: ignore[...]` suppresses the listed rules on one line. At the end of a line it covers that line; on a line of its own it covers the next line that is not blank or a comment:

```yaml
config:
  options:
    admin-password:  # charmlint: ignore[SECURITY-001]
      type: string
    # charmlint: ignore[secret-in-plain-config]  # set by the operator
    api-token:
      type: string
```

On a line of its own, the directive must come first; put any explanation after it.

In a requirements file, a requirement that continues over several lines (a pinned `ops` with `--hash` lines, say) is reported on its first line, and a comment can't follow the `\` that continues it. Put the directive on a line of its own above the requirement:

```text
# charmlint: ignore[SUPPLYCHAIN-006]
ops==3.7.1 \
    --hash=sha256:...
```

`# charmlint: file-ignore[...]`, wherever it appears, suppresses the listed rules across the whole file:

```python
# charmlint: file-ignore[CORRECTNESS-001]
```

Findings that anchor to a whole file rather than a line — a missing metadata field, say — can only be silenced by a file-level directive. In a TOML file that is every finding except those of the `ops` pinning rules (SUPPLYCHAIN-005 and SUPPLYCHAIN-006), which report the line of the requirement when it is written under a `[table]` header, and the file when it is written another way, such as with a dotted key or in an inline table.

### Suppressing everything

`# charmlint: ignore` suppresses every finding on the line it governs, and `# charmlint: file-ignore` every finding in the file:

```yaml
# charmlint: file-ignore
config:
  options:
    admin-password:  # charmlint: ignore
      type: string
```

`ignore` never reaches beyond the one line it governs. To silence a whole file, use `file-ignore`.

### The bare `# noqa` form

In YAML, an inline `# noqa` suppresses every finding on that line, and `# noqa: SECURITY-001, METADATA-002` suppresses the listed rules:

```yaml
config:
  options:
    admin-password:  # noqa
      type: string
```

In Python files, charmlint only considers `# charmlint:` directives; `# noqa` is for ruff. TOML files, requirements files and `tox.ini` only have the `# charmlint:` forms too.
