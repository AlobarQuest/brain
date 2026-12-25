"""The admin screen's HTML. No JavaScript: every action is a link or a form post."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

from fastmcp.tools.base import Tool

from src.core.admin.forms import Field
from src.core.admin.markup import Markup, html
from src.core.admin.tools import ERASE_TOOL, Affected, Outcome, is_write
from src.core.changes import CHANGE_TYPE, PendingChange
from src.core.governance import ACK_REQUIRED_KINDS, STATUS_PROPOSED
from src.core.record_store import as_dict
from src.core.records import RecordType

_STYLE = Markup("""
:root { color-scheme: light dark; --line: light-dark(#d0d4da, #41464e);
  --soft: light-dark(#f4f5f7, #22262b); --muted: light-dark(#59616b, #a5adb8);
  --link: light-dark(#0b57d0, #a8c7fa); --bad: light-dark(#b3261e, #f2b8b5);
  --good: light-dark(#146c2e, #8fd6a0); }
body { font: 1rem/1.5 system-ui, sans-serif; max-width: 70rem; margin: 0 auto; padding: 1rem; }
a { color: var(--link); }
nav { display: flex; flex-wrap: wrap; gap: .25rem 1.25rem; align-items: baseline;
  border-bottom: 1px solid var(--line); padding-bottom: .75rem; }
nav strong { font-size: 1.1rem; }
nav a[aria-current] { font-weight: 600; text-decoration: none; color: inherit; }
h1 { font-size: 1.4rem; } h2 { font-size: 1.1rem; margin: 0 0 .5rem; }
.card { border: 1px solid var(--line); border-radius: .5rem; padding: 1rem; margin: 1rem 0; }
.muted { color: var(--muted); } .bad { color: var(--bad); } .good { color: var(--good); }
.actions { display: flex; flex-wrap: wrap; gap: 1rem; align-items: end; margin-top: 1rem; }
dl { display: grid; grid-template-columns: minmax(8rem, max-content) 1fr; gap: .25rem 1rem; }
dt { color: var(--muted); } dd { margin: 0; min-width: 0; }
pre, .text { white-space: pre-wrap; overflow-wrap: anywhere; margin: 0; }
pre { background: var(--soft); padding: .5rem; border-radius: .25rem; font-size: .875rem; }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: start; vertical-align: top; padding: .5rem;
  border-bottom: 1px solid var(--line); }
.compare td { width: 45%; }
td { overflow-wrap: break-word; } td .actions { margin-top: 0; }
label { display: block; font-weight: 600; }
.field { margin: 1rem 0; }
input, select, textarea, button { font: inherit; padding: .4rem .6rem; }
textarea { width: 100%; box-sizing: border-box; field-sizing: content; min-height: 2.6rem;
  max-height: 60vh; }
.check { display: flex; gap: .5rem; font-weight: 400; }
button { cursor: pointer; }
.danger { color: var(--bad); border: 1px solid var(--bad); background: transparent;
  border-radius: .25rem; }
@media (max-width: 40rem) { dl { grid-template-columns: 1fr; } dd { margin-bottom: .5rem; } }
""")


@dataclass(frozen=True)
class Site:
    """What every page of one brain's screen shows around its content."""

    brain: str
    revision: str
    record_types: Sequence[str]

    def page(self, title: str, body: Markup, current: str = "") -> str:
        links = [("/pending", "Pending"), ("/tools", "Tools")]
        links += [(_records_url(name), name) for name in self.record_types]
        nav = [
            html(t'<a href="{url}" aria-current="page">{label}</a>')
            if url == current
            else html(t'<a href="{url}">{label}</a>')
            for url, label in links
        ]
        return html(t"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} - {self.brain} brain</title><style>{_STYLE}</style></head>
<body><nav><strong>{self.brain} brain</strong>{nav}</nav>
<main><h1>{title}</h1>{body}</main>
<footer class="muted"><small>Build {self.revision[:12]}</small></footer></body></html>""")


def _records_url(record_type: str) -> str:
    return f"/records/{quote(record_type, safe='')}"


def record_url(record_type: str, record_id: Any) -> str:
    return f"{_records_url(record_type)}/{quote(str(record_id), safe='')}"


def deleted_url(record_type: str) -> str:
    return f"/deleted/{quote(record_type, safe='')}"


def _tool_url(name: str) -> str:
    return f"/tools/{quote(name, safe='')}"


def _value(value: Any) -> Markup:
    if value is None or value == "":
        return html(t'<span class="muted">none</span>')
    if isinstance(value, dict | list):
        return html(t"<pre>{json.dumps(value, indent=2, ensure_ascii=False)}</pre>")
    return html(t'<div class="text">{value}</div>')


def _definition(data: Mapping[str, Any]) -> Markup:
    rows = [html(t"<dt>{key}</dt><dd>{_value(value)}</dd>") for key, value in data.items()]
    return html(t"<dl>{rows}</dl>")


def _hidden(values: Mapping[str, str]) -> list[Markup]:
    return [html(t'<input type="hidden" name="{k}" value="{v}">') for k, v in values.items()]


def _review_forms(record_type: str, row: Any, despite: str) -> Markup:
    """Approve and Reject. Both post to the tool routes, like every other write. ``despite``
    names what the reviewer has to acknowledge, if anything."""
    ids = _hidden({"record_type": record_type, "id": str(row.id), "_from": "pending"})
    acknowledge = (
        html(t"""<label class="check"><input type="checkbox" name="acknowledge_conflict"
 value="true" required> Approve despite {despite}</label>""")
        if despite
        else None
    )
    reason_id = f"reason-{record_type}-{row.id}"
    return html(t"""<div class="actions">
<form method="post" action="/tools/approve">{ids}{acknowledge}<button>Approve</button></form>
<form method="post" action="/tools/reject">{ids}<input type="hidden" name="_confirm" value="yes">
<label for="{reason_id}">Reason to reject</label>
<input id="{reason_id}" name="reason" required>
<button class="danger">Reject</button></form></div>""")


def _to_acknowledge(row: Any) -> str:
    unsettled = row.conflict_kind in ACK_REQUIRED_KINDS and row.conflict_acknowledged_at is None
    return f"the {row.conflict_kind} conflict" if unsettled else ""


def _conflict(row: Any) -> Markup | None:
    if row.conflict_kind is None:
        return None
    return html(
        t'<p class="bad"><strong>Conflict: {row.conflict_kind}.</strong> {row.conflict_note}</p>'
    )


def _notice(done: str) -> Markup | None:
    return html(t'<p class="good" role="status">{done}</p>') if done else None


def pending(waiting: list[tuple[str, RecordType, Any]], moved: set[int], done: str) -> Markup:
    """``moved`` holds the changes whose record changed after they were proposed."""
    if not waiting:
        return html(t"{_notice(done)}<p>Nothing is waiting for approval.</p>")
    cards = [
        _change_card(row, row.id in moved)
        if name == CHANGE_TYPE
        else html(t"""<article class="card"><h2>
<a href="{record_url(name, row.id)}">{name} {row.id}</a>: {record.title(row)}</h2>
{_conflict(row)}{_definition(_filled(row))}
{_review_forms(name, row, _to_acknowledge(row))}</article>""")
        for name, record, row in waiting
    ]
    return html(t"{_notice(done)}<p>{len(waiting)} waiting.</p>{cards}")


def _change(change: PendingChange) -> Markup:
    """A proposed change, field by field, with the full text."""
    if change.action == "delete":
        return _definition({k: v for k, v in change.before.items() if v not in (None, "", [], {})})
    return _comparison(
        ("Before", "Proposed"),
        [(k, change.before.get(k), v) for k, v in change.fields.items()],
    )


def _comparison(heads: tuple[str, str], rows: list[tuple[str, Any, Any]]) -> Markup:
    cells = [
        html(t"""<tr><th scope="row">{name}</th><td>{_value(left)}</td>
<td>{_value(right)}</td></tr>""")
        for name, left, right in rows
    ]
    return html(t"""<div class="scroll"><table class="compare"><thead><tr><th scope="col">Field</th>
<th scope="col">{heads[0]}</th><th scope="col">{heads[1]}</th></tr></thead>
<tbody>{cells}</tbody></table></div>""")


def _change_card(change: PendingChange, moved: bool) -> Markup:
    record = record_url(change.record_type, change.record_id)
    warning = (
        html(t"""<p class="bad"><strong>The record changed after this was proposed.</strong>
Open it before you decide.</p>""")
        if moved
        else None
    )
    despite = " and ".join(filter(None, [_to_acknowledge(change), moved and "the newer version"]))
    return html(t"""<article class="card"><h2>{change.action.capitalize()}
<a href="{record}">{change.record_type}</a>: {change.record_title}</h2>
<p class="muted">Proposed by {change.proposed_by} on {_when(change)}</p>
{_conflict(change)}{warning}{_change(change)}
{_review_forms(CHANGE_TYPE, change, despite)}</article>""")


def _filled(row: Any) -> dict[str, Any]:
    return {k: v for k, v in as_dict(row).items() if v not in (None, "", [], {})}


def record_list(
    name: str,
    record: RecordType,
    rows: list[Any],
    statuses: list[str],
    *,
    status: str,
    query: str,
    page: int,
    more: bool,
    deletable: bool,
) -> Markup:
    gone = html(t'<a href="{deleted_url(name)}">Deleted records</a>') if deletable else None
    options = [
        html(t'<option value="{s}" selected>{s}</option>')
        if s == status
        else html(t'<option value="{s}">{s}</option>')
        for s in statuses
    ]
    select = (
        html(t"""<div><label for="status">Status</label>
<select id="status" name="status"><option value="">all</option>{options}</select></div>""")
        if statuses
        else None
    )
    items = [
        html(t"""<tr><td><a href="{record_url(name, row.id)}">{record.title(row)[:200]}</a></td>
<td>{getattr(row, "status", None) if statuses else None}</td><td>{_when(row)}</td></tr>""")
        for row in rows
    ]

    def turn(number: int, label: str) -> Markup:
        params = urlencode({"status": status, "q": query, "page": number})
        return html(t'<a href="{_records_url(name)}?{params}">{label}</a>')

    turns = [turn(page - 1, "Newer")] if page > 1 else []
    turns += [turn(page + 1, "Older")] if more else []
    table = (
        html(t"""<div class="scroll"><table><thead><tr><th scope="col">Record</th>
<th scope="col">Status</th><th scope="col">Date</th></tr></thead>
<tbody>{items}</tbody></table></div>""")
        if rows
        else html(t"<p>No records match.</p>")
    )
    return html(t"""<form class="actions" method="get">{select}
<div><label for="q">Text contains</label><input id="q" name="q" type="search" value="{query}"></div>
<button>Filter</button>{gone}</form>{table}<p class="actions">{turns}</p>""")


def _when(row: Any) -> str:
    moment = getattr(row, "created_at", None) or getattr(row, "updated_at", None)
    return moment.strftime("%Y-%m-%d") if moment else ""


def _post_button(
    tool: str, label: str, values: Mapping[str, str], *, danger: bool = False
) -> Markup:
    style = Markup(' class="danger"') if danger else None
    return html(t"""<form method="post" action="{_tool_url(tool)}">
{_hidden({**values, "_from": "record"})}<button{style}>{label}</button></form>""")


def record_detail(
    name: str, record: RecordType, row: Any, *, changeable: bool, done: str
) -> Markup:
    data = as_dict(row)
    url = record_url(name, row.id)
    actions = None
    if changeable:
        ids = {"record_type": name, "id": str(row.id)}
        actions = html(t"""<div class="actions"><a href="{url}/edit">Edit</a>
<a href="{url}/history">History</a>
{_post_button("delete", "Delete", ids, danger=True)}
{_post_button(ERASE_TOOL, "Erase for good", ids, danger=True)}</div>""")
    review = (
        _review_forms(name, row, _to_acknowledge(row))
        if data.get("status") == STATUS_PROPOSED and name != CHANGE_TYPE
        else None
    )
    conflict = _conflict(row) if "conflict_kind" in data else None
    body = _change(row) if name == CHANGE_TYPE else _definition(data)
    return html(t"{_notice(done)}<p>{record.title(row)}</p>{actions}{conflict}{body}{review}")


def edit_form(
    form_fields: list[Field], values: Mapping[str, str], base: int, problem: str = ""
) -> Markup:
    controls = [_field(f, values.get(f.name, "")) for f in form_fields]
    error = html(t'<p class="bad" role="alert">{problem}</p>') if problem else None
    return html(t"""{error}<p>The record keeps its ID. The version you replace stays in its
history.</p><form method="post">{controls}<input type="hidden" name="_base" value="{base}">
<label class="check"><input type="checkbox" name="_allow_retired" value="true">
Allow a retired host address in the text</label>
<p class="actions"><button>Save</button></p></form>""")


def record_history(name: str, found: Mapping[str, Any], current: dict | None) -> Markup:
    """Each old version, with the fields that the next version changed."""
    versions = found["versions"]
    if not versions:
        return html(t"<p>This record has no old versions.</p>")
    cards = []
    newer = current
    for entry in versions:
        old = entry["record"]
        ids = {"record_type": name, "id": str(found["id"]), "version": str(entry["version"])}
        body = (
            _definition({k: v for k, v in old.items() if v not in (None, "", [], {})})
            if newer is None
            else _comparison(
                ("This version", "Next version"),
                [
                    (k, v, newer.get(k))
                    for k, v in old.items()
                    if v != newer.get(k) and k != "updated_at"
                ],
            )
        )
        cards.append(
            html(t"""<article class="card"><h2>Version {entry["version"]}</h2>
<p class="muted">{entry["change"].capitalize()} {entry["at"][:16].replace("T", " ")} UTC,
by {entry["by"] or "unknown"}</p>{body}
<div class="actions">{_post_button("restore", "Restore this version", ids)}</div></article>""")
        )
        newer = old
    return html(t"{cards}")


def deleted(name: str, entries: list[dict[str, Any]], done: str) -> Markup:
    if not entries:
        return html(t"{_notice(done)}<p>No deleted records are kept.</p>")
    rows = []
    for entry in entries:
        ids = {"record_type": name, "id": str(entry["id"])}
        rows.append(
            html(t"""<tr><td><a href="{record_url(name, entry["id"])}/history">
{entry["title"][:200]}</a></td><td>{entry["at"][:10]}</td><td>{entry["by"] or "unknown"}</td>
<td><div class="actions">{_post_button("restore", "Restore", ids)}
{_post_button(ERASE_TOOL, "Erase for good", ids, danger=True)}</div></td></tr>""")
        )
    return html(t"""{_notice(done)}<div class="scroll"><table><thead><tr>
<th scope="col">Record</th><th scope="col">Deleted</th><th scope="col">By</th>
<th scope="col">Actions</th></tr></thead><tbody>{rows}</tbody></table></div>""")


def _first_line(tool: Tool) -> str:
    return (tool.description or "").strip().split("\n\n")[0]


def tool_list(tools: list[Tool], removes: Mapping[str, bool]) -> Markup:
    def group(title: str, members: list[Tool]) -> Markup:
        rows = [
            html(t"""<tr><td><a href="{_tool_url(m.name)}">{m.name}</a>
{html(t'<strong class="bad">removes records</strong>') if removes[m.name] else None}</td>
<td>{_first_line(m)}</td></tr>""")
            for m in members
        ]
        return html(t"""<h2>{title}</h2><div class="scroll"><table><thead><tr>
<th scope="col">Tool</th><th scope="col">What it does</th></tr></thead>
<tbody>{rows}</tbody></table></div>""")

    writes = [t for t in tools if is_write(t.name)]
    reads = [t for t in tools if not is_write(t.name)]
    return html(t"{group('Change data', writes)}{group('Read data', reads)}")


def _control(field: Field, value: str) -> Markup:
    fid = f"arg-{field.name}"
    required = Markup(" required") if field.required else None
    if field.kind == "bool":
        options = [
            html(t'<option value="{v}" selected>{label}</option>')
            if v == value
            else html(t'<option value="{v}">{label}</option>')
            for v, label in (("", "use the default"), ("true", "true"), ("false", "false"))
        ]
        return html(t'<select id="{fid}" name="{field.name}"{required}>{options}</select>')
    # The newline keeps a value's own leading newline: HTML drops the first one.
    return html(t'<textarea id="{fid}" name="{field.name}" rows="1"{required}>\n{value}</textarea>')


_KIND_HINT = {"lines": "one per line", "json": "JSON"}


def _field(field: Field, value: str) -> Markup:
    hints = [_KIND_HINT[field.kind]] if field.kind in _KIND_HINT else []
    if field.required:
        hints.append("required")
    elif field.default is None:
        hints.append("optional")
    else:
        hints.append(f"default: {json.dumps(field.default)}")
    return html(t"""<div class="field"><label for="arg-{field.name}">{field.name}
<span class="muted">({", ".join(hints)})</span></label>{_control(field, value)}</div>""")


def tool_form(
    tool: Tool, form_fields: list[Field], values: Mapping[str, str], error: str, removes: bool
) -> Markup:
    problem = html(t'<p class="bad" role="alert">{error}</p>') if error else None
    warning = (
        html(t'<p class="bad">This tool can remove a record. You confirm before it runs.</p>')
        if removes
        else None
    )
    controls = [_field(f, values.get(f.name, f.initial)) for f in form_fields]
    return html(t"""<p class="text">{tool.description}</p>{warning}{problem}
<form method="post" action="{_tool_url(tool.name)}">{controls}<button>Run</button></form>""")


def restore_anyway(refused: Markup, posted: Mapping[str, str]) -> Markup:
    """The refusal, with a button for text that names an old address on purpose."""
    again = {k: v for k, v in posted.items() if k != "_from"} | {"allow_retired": "true"}
    return html(t"""{refused}<p>The record names a retired host address. If that's part of its
history, restore it as it is.</p>
<div class="actions">{_post_button("restore", "Restore anyway", again)}</div>""")


_KEPT = {
    ERASE_TOOL: "Every copy in this database is removed. You can't undo this.",
    "delete": "You can restore it later from the deleted records page.",
}


def confirm(
    tool: str, hit: Affected, posted: Mapping[str, str], effect: Mapping[str, Any]
) -> Markup:
    """``effect`` is what a delete would answer: what goes along, or what stands in the way."""
    named = f"{hit.record_type} {hit.value}"
    if hit.before is None:
        return html(t'<p class="bad" role="alert">There is no {named}, so nothing was run.</p>')
    if effect.get("error") == "in_use":
        return html(t"""<p class="bad" role="alert">{named} is still in use, so nothing was run.
These records refer to it:</p>{_definition(effect["used_by"])}""")
    along = [f"{count} {kind}" for kind, count in effect.get("also_deleted", {}).items()]
    also = html(t"<strong>This also removes {', '.join(along)}.</strong>") if along else None
    kept = _KEPT.get(tool, "Agents stop getting this version of the record.")
    return html(t"""<p class="bad">You are about to run <strong>{tool}</strong> on {named}.
{also} {kept}</p>
<form class="actions" method="post" action="{_tool_url(tool)}">{_hidden(posted)}
<input type="hidden" name="_confirm" value="yes"><button class="danger">Confirm {tool}</button>
<a href="/">Cancel</a></form><div class="card">{_definition(hit.before)}</div>""")


def result(tool: str, outcome: Outcome) -> Markup:
    verdict = (
        html(t'<p class="good" role="status">{tool} finished.</p>')
        if outcome.ok
        else html(t'<p class="bad" role="alert">{tool} failed.</p>')
    )
    return html(t"""{verdict}{_definition(outcome.data)}
<p class="actions"><a href="{_tool_url(tool)}">Run {tool} again</a>
<a href="/pending">Pending</a></p>""")
