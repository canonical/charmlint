---
myst:
  html_meta:
    description: Reference for charmlint's configuration, including how to select and ignore rules and how to suppress individual findings.
---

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

Case is significant. Rule IDs and categories are upper-case, and rule names are lower-case, so `security-001` isn't valid.

When `select` and `ignore` in the config disagree, the more specific spelling wins, whichever list it's in. For example, `select = ["secret-in-plain-config"]` with `ignore = ["SECURITY"]` runs that one rule and no other security rule, and `select = ["SECURITY"]` with `ignore = ["SECURITY-001"]` runs every security rule except SECURITY-001.

On the command line, `--select` sets the rules to run, and the configuration's `select` and `ignore` no longer apply. For example, with `ignore = ["SECURITY-001"]` in the config, `charmlint --select SECURITY-001 .` runs SECURITY-001.

`--ignore` adds to `ignore`. `--select` and `--ignore` together follow the configuration's rule that the more specific spelling wins. For example, `--select SECURITY --ignore SECURITY-001` runs every security rule except SECURITY-001. A command line that selects and ignores the same rule, such as `--select SECURITY-001 --ignore SECURITY-001`, is an error, as it is in the config file. This is how ruff behaves.

## Suppressing findings inline

Individual findings can be silenced from within a charm's YAML, Python and Terraform files, with ruff-style suppression comments. Codes inside a directive are the same three spellings as `select` and `ignore` accept: rule ID, rule name, or category.

`# charmlint: ignore[...]` suppresses the listed rules on one line. At the end of a line, it covers that line. On a line of its own, it covers the next line that isn't blank or a comment:

```yaml
config:
  options:
    admin-password:  # charmlint: ignore[SECURITY-001]
      type: string
    # charmlint: ignore[secret-in-plain-config]  # set by the operator
    api-token:
      type: string
```

On a line of its own, the directive must come first. Put any explanation after it.

`# charmlint: file-ignore[...]`, wherever it appears, suppresses the listed rules across the whole file:

```python
# charmlint: file-ignore[CORRECTNESS-001]
```

Findings that anchor to a whole file rather than a line, such as a missing metadata field, can only be silenced by a file-level directive.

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

In Python and Terraform files, charmlint only considers `# charmlint:` directives. In Python, `# noqa` is for ruff.

### Terraform files

In a `.tf` file, a directive can start with `//` as well as `#`:

```terraform
variable "channel" {} // charmlint: ignore[TERRAFORM]
```

Directives in `/* */` comments aren't recognised.
