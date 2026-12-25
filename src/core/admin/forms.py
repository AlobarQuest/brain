"""Turn a tool's input schema into form fields, and a posted form back into arguments."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from src.core.governance import APPROVER_IDENTITY

# Arguments that name the person writing. Left blank, the tools record an agent's default.
_IDENTITY_ARGS = ("proposed_by", "updated_by")


class FormError(ValueError):
    """A posted value that cannot be turned into the argument's type."""


@dataclass(frozen=True)
class Field:
    name: str
    kind: Literal["text", "bool", "lines", "json"]
    required: bool
    default: Any
    initial: str = ""


def _kind(schema: dict[str, Any]) -> Literal["text", "bool", "lines", "json"]:
    options = [s for s in schema.get("anyOf", [schema]) if s.get("type") != "null"]
    types = {s.get("type") for s in options}
    if types == {"boolean"}:
        return "bool"
    if types == {"array"} and options[0].get("items", {}).get("type") == "string":
        return "lines"
    # Numbers stay text: FastMCP validates "5" as an integer and reports a bad one.
    return "text" if types <= {"string", "integer", "number"} else "json"


def fields(parameters: dict[str, Any]) -> list[Field]:
    required = parameters.get("required", [])
    return [
        Field(
            name,
            _kind(schema),
            name in required,
            schema.get("default"),
            APPROVER_IDENTITY if name in _IDENTITY_ARGS else "",
        )
        for name, schema in parameters.get("properties", {}).items()
    ]


def _value(field: Field, raw: str) -> Any:
    if field.kind == "bool":
        if raw not in ("true", "false"):
            raise FormError(f"{field.name}: choose true or false")
        return raw == "true"
    if field.kind == "lines":
        return [line.strip() for line in raw.splitlines() if line.strip()]
    if field.kind == "json":
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise FormError(f"{field.name}: not valid JSON ({exc})") from exc
    return raw


def parse(form_fields: list[Field], posted: Mapping[str, str]) -> dict[str, Any]:
    """The tool's arguments. A blank field is left out, so the tool applies its own default."""
    args: dict[str, Any] = {}
    for field in form_fields:
        # A browser posts CRLF line ends; stored text and its hash use LF.
        raw = posted.get(field.name, "").replace("\r\n", "\n")
        if raw.strip():
            args[field.name] = _value(field, raw)
        elif field.required:
            raise FormError(f"{field.name} is required")
    return args
