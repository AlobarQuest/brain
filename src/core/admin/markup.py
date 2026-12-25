"""HTML from template strings. Every interpolated value is escaped unless it is ``Markup``."""

from __future__ import annotations

from html import escape
from string.templatelib import Template


class Markup(str):
    """Text that is already HTML."""


def _render(value: object) -> str:
    if isinstance(value, Markup):
        return value
    if value is None:
        return ""
    if isinstance(value, list):
        return "".join(_render(v) for v in value)
    return escape(str(value), quote=True)


def html(template: Template) -> Markup:
    return Markup(
        "".join(part if isinstance(part, str) else _render(part.value) for part in template)
    )
