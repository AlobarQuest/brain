"""Routes of the admin screen. Everything shown comes from the brain's registry."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Annotated, Any
from urllib.parse import parse_qsl, quote, urlsplit

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastmcp.tools.base import Tool
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from src.core import record_store as store
from src.core.address_guard import RETIRED_ADDRESS
from src.core.admin import audit, forms, pages
from src.core.admin.markup import Markup
from src.core.admin.tools import ERASE_TOOL, ToolRunner
from src.core.changes import CHANGE_TYPE, Changes
from src.core.config import get_settings
from src.core.governance import STATUS_PROPOSED
from src.core.record_service import MAX_FOUND
from src.core.records import RecordType, governed_models
from src.core.registry import load_brain

# The PMO, the only site that can show this screen inside a page.
_PMO = "https://work.alobar.net"
_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        f"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors {_PMO}"
    ),
}


def _tailnet_host(request: Request) -> bool:
    """Whether the browser reached this screen by an address, a bare machine name, or a
    Tailscale name. A website that points its own domain at this port (DNS rebinding) shows
    that domain here, and would otherwise count as the same origin."""
    host = urlsplit(f"//{request.headers.get('host', '')}").hostname or ""
    try:
        ip_address(host)
    except ValueError:
        return host != "" and ("." not in host or host.endswith(".ts.net"))
    return True


def _same_origin(request: Request) -> bool:
    """Whether a post came from this screen. Browsers always send Origin on a form post, so
    this stops another site's page from submitting one here."""
    origin = request.headers.get("origin")
    return origin is not None and urlsplit(origin).netloc == request.headers.get("host")


async def _posted(request: Request) -> dict[str, str]:
    body = (await request.body()).decode("utf-8", errors="replace")
    return dict(parse_qsl(body, keep_blank_values=True))


@dataclass(frozen=True)
class Screen:
    """One brain's screen, built once and handed to every route."""

    runner: ToolRunner
    records: dict[str, RecordType]  # the brain's record types, then the admin log
    site: pages.Site

    def record_type(self, name: str) -> RecordType:
        if name not in self.records:
            raise HTTPException(404, f"This brain holds no {name} records")
        return self.records[name]

    async def row(
        self, name: str, record_id: str, *, editable: bool = False
    ) -> tuple[RecordType, Any]:
        record = self.record_type(name)
        row = await store.find(record, record_id)
        if row is None:
            raise HTTPException(404, f"There is no {name} {record_id}")
        if editable and not record.editable:
            raise HTTPException(404, f"The screen can't edit {name} records")
        return record, row

    async def tool(self, name: str) -> Tool:
        tool = await self.runner.get(name)
        if tool is None:
            raise HTTPException(404, f"This brain has no tool named {name}")
        return tool

    def page(self, title: str, body: Markup, *, at: str = "", status: int = 200) -> HTMLResponse:
        return HTMLResponse(self.site.page(title, body, at), status)


def _to_record(name: str, record_id: Any, done: str) -> Response:
    return RedirectResponse(f"{pages.record_url(name, record_id)}?done={quote(done)}", 303)


def _screen(request: Request) -> Screen:
    return request.app.state.screen


UseScreen = Annotated[Screen, Depends(_screen)]
router = APIRouter()


@router.get("/")
async def home() -> Response:
    return RedirectResponse("/pending", 303)


@router.get("/pending")
async def pending(screen: UseScreen, done: str = "") -> Response:
    waiting = [
        (name, screen.records[name], row)
        for name in governed_models(screen.runner.records)
        for row in await store.with_status(screen.records[name], STATUS_PROPOSED)
    ]
    changes = Changes(screen.runner.service)
    moved = {
        row.id for name, _, row in waiting if name == CHANGE_TYPE and await changes.has_moved(row)
    }
    return screen.page("Pending approvals", pages.pending(waiting, moved, done), at="/pending")


@router.get("/records/{name}")
async def record_list(
    screen: UseScreen,
    name: str,
    status: str = "",
    q: str = "",
    page: Annotated[int, Query(ge=1)] = 1,
) -> Response:
    record = screen.record_type(name)
    rows, more = await store.list_records(record, status=status, query=q, page=page)
    body = pages.record_list(
        name,
        record,
        rows,
        await store.statuses(record),
        status=status,
        query=q,
        page=page,
        more=more,
        deletable=name in screen.runner.service.records,
    )
    return screen.page(name, body, at=f"/records/{name}")


@router.get("/records/{name}/{record_id}")
async def record_detail(screen: UseScreen, name: str, record_id: str, done: str = "") -> Response:
    record, row = await screen.row(name, record_id)
    changeable = name in screen.runner.service.records
    body = pages.record_detail(name, record, row, changeable=changeable, done=done)
    return screen.page(f"{name} {record_id}", body)


@router.get("/records/{name}/{record_id}/edit")
async def edit_form(screen: UseScreen, name: str, record_id: str) -> Response:
    record, row = await screen.row(name, record_id, editable=True)
    form_fields = forms.edit_fields(record)
    values = {f.name: forms.shown(f, getattr(row, f.name)) for f in form_fields}
    base = await screen.runner.service.version_now(name, row.id)
    return screen.page(f"Edit {name} {record_id}", pages.edit_form(form_fields, values, base))


@router.post("/records/{name}/{record_id}/edit")
async def save_edit(screen: UseScreen, name: str, record_id: str, request: Request) -> Response:
    record, row = await screen.row(name, record_id, editable=True)
    posted = await _posted(request)
    form_fields = forms.edit_fields(record)
    base = await screen.runner.service.version_now(name, row.id)

    def again(problem: str) -> Response:
        body = pages.edit_form(form_fields, posted, base, problem)
        return screen.page(f"Edit {name} {record_id}", body, status=422)

    try:
        changed = forms.parse_edit(form_fields, posted, row)
    except forms.FormError as exc:
        return again(str(exc))
    if not changed:
        return _to_record(name, row.id, "Nothing changed")
    if posted.get("_base") != str(base):
        return again(
            "The record changed after you opened this form. These fields differ from it now: "
            f"{', '.join(changed)}. Save again to replace them."
        )
    allow_retired = posted.get("_allow_retired") == "true"
    outcome = await screen.runner.run(
        "update",
        {
            "record_type": name,
            "id": str(row.id),
            "fields": changed,
            "allow_retired": allow_retired,
        },
    )
    if not outcome.ok:
        return again(json.dumps(outcome.data, ensure_ascii=False))
    return _to_record(name, row.id, f"Saved: {', '.join(changed)}")


@router.get("/records/{name}/{record_id}/history")
async def record_history(screen: UseScreen, name: str, record_id: str) -> Response:
    screen.record_type(name)
    found = await screen.runner.service.history(name, record_id, limit=MAX_FOUND)
    if "error" in found:
        raise HTTPException(404, f"There is no {name} {record_id}")
    current = await screen.runner.service.current(name, found["id"])
    body = pages.record_history(name, found, current)
    return screen.page(f"History of {name} {record_id}", body)


@router.get("/deleted/{name}")
async def deleted(screen: UseScreen, name: str, done: str = "") -> Response:
    screen.record_type(name)
    found = await screen.runner.service.history(name, limit=MAX_FOUND)
    if "error" in found:
        raise HTTPException(404, f"The screen can't delete {name} records")
    body = pages.deleted(name, found["deleted"], done)
    return screen.page(f"Deleted {name} records", body)


@router.get("/tools")
async def tool_list(screen: UseScreen) -> Response:
    tools = await screen.runner.tools()
    body = pages.tool_list(tools, {t.name: screen.runner.removes(t.name) for t in tools})
    return screen.page("Tools", body, at="/tools")


@router.get("/tools/{name}")
async def tool_form(screen: UseScreen, name: str) -> Response:
    tool = await screen.tool(name)
    body = pages.tool_form(tool, forms.fields(tool.parameters), {}, "", screen.runner.removes(name))
    return screen.page(name, body)


@router.post("/tools/{name}")
async def run_tool(screen: UseScreen, name: str, request: Request) -> Response:
    """Every write on this screen arrives here, whichever button it came from."""
    tool = await screen.tool(name)
    posted = await _posted(request)
    form_fields = forms.fields(tool.parameters)
    try:
        args = forms.parse(form_fields, posted)
    except forms.FormError as exc:
        body = pages.tool_form(tool, form_fields, posted, str(exc), screen.runner.removes(name))
        return screen.page(name, body, status=422)
    if posted.get("_confirm") != "yes":
        hit = await screen.runner.affected(name, args)
        if hit.removes:
            effect = (
                await screen.runner.service.preview_delete(args["record_type"], args["id"])
                if name in ("delete", ERASE_TOOL) and hit.before
                else {}
            )
            return screen.page(f"Confirm {name}", pages.confirm(name, hit, posted, effect))
    outcome = await screen.runner.run(name, args)
    if outcome.ok and (then := posted.get("_from")):
        done = f"{name} finished: {args.get('record_type')} {args.get('id')}"
        if name == "restore":
            return _to_record(args["record_type"], args["id"], done)
        path = "/pending" if then == "pending" else pages.deleted_url(args["record_type"])
        return RedirectResponse(f"{path}?done={quote(done)}", 303)
    body = pages.result(name, outcome)
    if name == "restore" and outcome.data.get("error") == RETIRED_ADDRESS:
        body = pages.restore_anyway(body, posted)
    return screen.page(name, body, status=200 if outcome.ok else 422)


def create_admin_app(brain: Any | None = None) -> FastAPI:
    """Build the admin app. ``brain`` is for tests; production loads the configured one."""
    brain_type = get_settings().brain_type
    runner = ToolRunner(brain if brain is not None else load_brain(brain_type))
    records = {**runner.records, "admin_log": audit.RECORD}
    site = pages.Site(brain_type.value, os.environ.get("GIT_SHA", "unknown"), list(records))
    app = FastAPI(title="brain-admin", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.screen = Screen(runner, records, site)

    @app.middleware("http")
    async def guard(request: Request, call_next) -> Response:
        if not _tailnet_host(request):
            return PlainTextResponse("Open this screen by its tailnet name.", status_code=421)
        if request.method not in ("GET", "HEAD") and not _same_origin(request):
            return PlainTextResponse("Writes must come from this screen.", status_code=403)
        response = await call_next(request)
        response.headers.update(_HEADERS)
        return response

    app.include_router(router)
    return app
