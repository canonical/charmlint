"""Parsing a Terraform file into blocks.

This is the only module that imports ``python-hcl2``, which is an optional
dependency and slow to import. :mod:`charmlint._terraform` imports it when
there's a file to parse.
"""

import pathlib
from typing import Any

import hcl2

# python-hcl2 is built on lark, and raises its exceptions for a file that it
# can't parse, so lark comes with it rather than being in the terraform extra.
import lark
from hcl2 import utils
from hcl2.rules import base, containers, expressions, literal_rules

from . import _models as models
from ._yaml import FileLoadError


def load(file: pathlib.Path, source: str) -> list[models.TerraformBlock]:
    """Parse a ``.tf`` file into its top-level blocks.

    Raises :class:`~charmlint._yaml.FileLoadError` if it can't be read or parsed.
    """
    try:
        # Terraform accepts a byte order mark, but the parser doesn't.
        tree = hcl2.parses(file.read_text(encoding="utf-8-sig"), discard_comments=True)
    except (OSError, UnicodeDecodeError) as exc:
        raise FileLoadError(file, f"could not read: {exc}") from exc
    except lark.exceptions.UnexpectedInput as exc:
        raise FileLoadError(file, f"could not parse (line {exc.line})") from exc
    except lark.exceptions.LarkError as exc:
        raise FileLoadError(file, f"could not parse: {exc}") from exc
    return _blocks(tree.body, source)


def _blocks(body: base.BodyRule, source: str) -> list[models.TerraformBlock]:
    """Return the blocks directly inside *body*."""
    return [_block(child, source) for child in body.children if isinstance(child, base.BlockRule)]


def _block(rule: base.BlockRule, source: str) -> models.TerraformBlock:
    block_type, *labels = (str(_plain(label)) for label in rule.labels)
    arguments = {
        str(_plain(child.identifier)): _value(child.expression, source, _line(child))
        for child in rule.body.children
        if isinstance(child, base.AttributeRule)
    }
    line = _line(rule)
    return models.TerraformBlock(
        type=block_type,
        labels=tuple(labels),
        arguments=models.Yaml(
            value={name: node.value for name, node in arguments.items()},
            source=source,
            line=line,
            children=arguments,
        ),
        blocks=tuple(_blocks(rule.body, source)),
        source=source,
        line=line,
    )


def _value(rule: Any, source: str, line: int | None) -> models.Yaml:
    """Wrap an expression, recursing into the objects and lists written out in full.

    *line* is the line of the key, or of the element itself in a list.
    """
    inner = rule
    while isinstance(inner, expressions.ExprTermRule) and not inner.parentheses:
        inner = inner.expression
    if isinstance(inner, containers.ObjectRule):
        children = {
            _plain(element.key): _value(element.expression, source, _line(element))
            for element in inner.elements
        }
        return models.Yaml(
            value={key: node.value for key, node in children.items()},
            source=source,
            line=line,
            children=children,
        )
    if isinstance(inner, containers.TupleRule):
        elements = [_value(element, source, _line(element)) for element in inner.elements]
        return models.Yaml(
            value=[element.value for element in elements],
            source=source,
            line=line,
            elements=elements,
        )
    value = _plain(rule)
    if isinstance(inner, literal_rules.IdentifierRule):
        # The parser leaves a name on its own bare, which would look like a string.
        value = f"${{{value}}}"
    return models.Yaml(value=value, source=source, line=line)


def _plain(rule: Any) -> Any:
    """Return the Python value of *rule*, with an expression as ``${...}`` text."""
    return rule.serialize(
        utils.SerializationOptions(
            with_comments=False,
            explicit_blocks=False,
            preserve_heredocs=False,
            strip_string_quotes=True,
        )
    )


def _line(rule: Any) -> int | None:
    # The parsed tree only exposes positions through the Lark tree it converts to.
    return getattr(rule.to_lark().meta, "line", None)
