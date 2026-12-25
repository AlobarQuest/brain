"""Turn a tool's input schema into form fields, and a posted form back into arguments."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from src.core import record_store as store
from src.core.governance import APPROVER_IDENTITY
from src.core.record_service import edit_model
from src.core.records import RecordType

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


def edit_fields(record: RecordType) -> list[Field]:
    """A field for each value an edit can set. Only a column that allows null can be cleared."""
    columns = store.columns(record.model)
    properties = edit_model(record).model_json_schema()["properties"]
    return [
        Field(name, _kind(schema), not columns[name].nullable, None)
        for name, schema in properties.items()
    ]


def shown(field: Field, value: Any) -> str:
    """A stored value as its form field shows it."""
    if value is None:
        return ""
    if field.kind == "lines":
        return "\n".join(value)
    if field.kind == "json":
        return json.dumps(value, indent=2, ensure_ascii=False)
    return str(store.plain(value))


def parse_edit(form_fields: list[Field], posted: Mapping[str, str], row: Any) -> dict[str, Any]:
    """The values that differ from the record's. A blank field clears the value."""
    changed: dict[str, Any] = {}
    for field in form_fields:
        raw = _unix_lines(posted.get(field.name, ""))
        if raw == _unix_lines(shown(field, getattr(row, field.name))):
            continue
        if raw.strip():
            changed[field.name] = _value(field, raw)
        elif field.kind == "lines" and field.required:
            changed[field.name] = []
        elif field.required:
            raise FormError(f"{field.name} is required")
        else:
            changed[field.name] = None
    return changed


def _unix_lines(raw: str) -> str:
    """A browser posts CRLF line ends; stored text and its hash use LF."""
    return raw.replace("\r\n", "\n")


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
        raw = _unix_lines(posted.get(field.name, ""))
        if raw.strip():
            args[field.name] = _value(field, raw)
        elif field.required:
            raise FormError(f"{field.name} is required")
    return args
