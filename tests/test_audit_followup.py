"""Audit follow-up (owner decisions, Dec 2026).

A. Tools that take one record id on a route with no project in its path refuse
   a record that is not in the active project, and name the fix.
B. The new tools: notifications, change history, single-record reads,
   update_document, resolve_qr_code, reopen_note, single-item undo of a
   sign-off, the lock comment, the assignments of one training, package types
   and the original drawing files.
C. Descriptions and output that follow the API changes of the same round.

Pure unit tests: the HTTP transport is faked. Routes the API adds in parallel
(package types, reopen, variant=original, fulfilled_requests) are mocked to the
agreed contract.
"""

from __future__ import annotations

import base64
import json

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from qcdatabase_mcp import server
from qcdatabase_mcp.auth import DEFAULT_SCOPES
from qcdatabase_mcp.client import QCClient

P = "p1"
OTHER = "p2"


class _Store:
    def get_active_project(self):
        return {"id": P, "name": "Unit 2"}

    def clear_token(self):
        pass


class _Calls(list):
    def __init__(self):
        super().__init__()
        self.responses: dict[tuple[str, str], object] = {}
        self.default: object = {"id": "x", "project": P}

    def routes(self):
        return [(r.method, r.url.path) for r in self]

    def writes(self):
        return [(r.method, r.url.path) for r in self if r.method != "GET"]

    def body(self, i=-1):
        r = self[i]
        return json.loads(r.content) if r.content else None


@pytest.fixture
def calls(monkeypatch):
    seen = _Calls()

    def handler(request: httpx.Request):
        request.read()
        seen.append(request)
        body = seen.responses.get((request.method, request.url.path), seen.default)
        if callable(body):
            body = body(request)
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(200, json=body)

    http = httpx.Client(base_url="https://qc.test", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(server, "client", lambda: QCClient(store=_Store(), access_token="tok", http=http))
    monkeypatch.setattr(server, "require_project", lambda: P)
    monkeypatch.setattr(server.hosted, "hosted_enabled", lambda: False)
    return seen


def _tools():
    return {t.name: t for t in server.mcp._tool_manager.list_tools()}


def _desc(name: str) -> str:
    return " ".join(_tools()[name].description.split())


# ===========================================================================
# A. the active project
# ===========================================================================
# (tool, arguments, the read that checks the record)
RESTRICTED = [
    ("update_job", ("j1",), {"name": "N"}, "/api/jobs/j1/"),
    ("get_job", ("j1",), {}, "/api/jobs/j1/"),
    ("update_package", ("k1",), {"name": "N"}, "/api/packages/k1/"),
    ("get_package", ("k1",), {}, "/api/packages/k1/"),
    ("update_line_spec", ("ls1",), {"name": "N"}, "/api/line-specs/ls1/"),
    ("get_line_spec", ("ls1",), {}, "/api/line-specs/ls1/"),
    ("attach_line_spec_documents", ("ls1", "d1"), {}, "/api/line-specs/ls1/"),
    ("detach_line_spec_documents", ("ls1", "d1"), {}, "/api/line-specs/ls1/"),
    ("generate_line_spec_requirements", ("ls1",), {}, "/api/line-specs/ls1/"),
    ("get_document", ("d1",), {}, "/api/documents/d1/"),
    ("update_document", ("d1",), {"title": "T"}, "/api/documents/d1/"),
    ("set_document_extracted_data", ("d1", '{"a": 1}'), {}, "/api/documents/d1/"),
    ("delete_document", ("d1",), {}, "/api/documents/d1/"),
    ("get_document_history", ("d1",), {}, "/api/documents/d1/"),
    ("get_drawing", ("w1",), {}, "/api/drawings/w1/"),
    ("get_drawing_history", ("w1",), {}, "/api/drawings/w1/"),
    ("update_drawing", ("w1",), {"title": "T"}, "/api/drawings/w1/"),
    ("bulk_create_map_items", ("w1", "s1", '[{"label": "W1"}]'), {}, "/api/drawings/w1/"),
    ("bulk_update_map_items", ("w1", "s1", '[{"id": "m1", "data": {}}]'), {}, "/api/drawings/w1/"),
    ("get_map_item", ("m1",), {}, "/api/mapping/items/m1/"),
    ("get_map_item_history", ("m1",), {}, "/api/mapping/items/m1/"),
    ("update_map_item", ("m1",), {"notes": "n"}, "/api/mapping/items/m1/"),
    ("mark_map_item_complete", ("m1",), {}, "/api/mapping/items/m1/"),
    ("mark_map_item_accepted", ("m1",), {}, "/api/mapping/items/m1/"),
    ("add_map_item_repair", ("m1", "R"), {}, "/api/mapping/items/m1/"),
    ("bulk_mark_map_items_complete", ("m1,m2",), {}, "/api/mapping/items/m1/"),
    ("bulk_mark_map_items_accepted", ("m1,m2",), {}, "/api/mapping/items/m1/"),
    ("undo_map_item_complete", ("m1",), {}, "/api/mapping/items/m1/"),
    ("undo_map_item_accepted", ("m1",), {}, "/api/mapping/items/m1/"),
]


@pytest.mark.parametrize("name, args, kwargs, read", RESTRICTED, ids=[r[0] for r in RESTRICTED])
def test_a_record_of_another_project_is_refused(calls, name, args, kwargs, read):
    calls.default = {"id": "x", "project": OTHER, "secret": "do-not-show"}
    with pytest.raises(ToolError) as exc:
        getattr(server, name)(*args, **kwargs)
    text = str(exc.value)
    # One read, nothing written, and the message names the fix.
    assert calls.routes() == [("GET", read)]
    assert f"belongs to project {OTHER}" in text and f"active project {P}" in text
    assert "set_project" in text
    assert "do-not-show" not in text


@pytest.mark.parametrize("name, args, kwargs, read", RESTRICTED, ids=[r[0] for r in RESTRICTED])
def test_a_record_of_the_active_project_goes_through(calls, name, args, kwargs, read):
    getattr(server, name)(*args, **kwargs)
    assert calls.routes()[0] == ("GET", read)
    # A read tool makes no second call on the record; every other tool goes on
    # to its own route.
    if name not in ("get_job", "get_package", "get_line_spec", "get_document",
                    "get_drawing", "get_map_item"):
        assert len(calls) >= 2


@pytest.mark.parametrize("project", [None, "", {}])
def test_a_record_without_a_project_is_refused(calls, project):
    calls.default = {"id": "d1", "project": project}
    with pytest.raises(ToolError, match="has no project in its API record"):
        server.get_document("d1")


def test_project_may_be_a_nested_object_and_ids_compare_case_blind(calls, monkeypatch):
    monkeypatch.setattr(server, "require_project", lambda: "ABCD-01")
    calls.default = {"id": "j1", "project": {"id": "abcd-01", "name": "Unit 2"}, "name": "Job"}
    assert '"name": "Job"' in server.get_job("j1")


def test_bulk_map_sign_off_checks_the_first_id_that_exists(calls):
    calls.responses[("GET", "/api/mapping/items/m1/")] = httpx.Response(404, json={"detail": "Not found."})
    calls.responses[("GET", "/api/mapping/items/m2/")] = {"id": "m2", "project": OTHER}
    with pytest.raises(ToolError, match="set_project"):
        server.bulk_mark_map_items_complete("m1, m2, m3")
    assert calls.routes() == [("GET", "/api/mapping/items/m1/"), ("GET", "/api/mapping/items/m2/")]


def test_bulk_map_sign_off_with_no_id_found_writes_nothing(calls):
    calls.default = httpx.Response(404, json={"detail": "Not found."})
    with pytest.raises(ToolError, match="None of these map items was found in the active project"):
        server.bulk_mark_map_items_accepted("m1, m2")
    assert calls.writes() == []


def test_restore_document_uses_the_route_that_takes_the_project(calls):
    calls.responses[("POST", "/api/documents/bulk-restore/")] = {"success": True, "restored": 1}
    assert "restored" in server.restore_document("d1")
    assert calls.routes() == [("POST", "/api/documents/bulk-restore/")]
    assert calls.body() == {"project": P, "ids": ["d1"]}


def test_restore_document_of_another_project_names_the_fix(calls):
    calls.responses[("POST", "/api/documents/bulk-restore/")] = httpx.Response(
        404, json={"error": "One or more documents were not found."})
    with pytest.raises(ToolError) as exc:
        server.restore_document("d1")
    assert "set_project" in str(exc.value) and "list_deleted_documents" in str(exc.value)


def test_a_malformed_code_is_still_refused_before_the_read(calls):
    for name, args in (("delete_document", ("d1",)), ("set_document_extracted_data", ("d1", "{}")),
                       ("bulk_update_map_items", ("w1", "s1", "[]")), ("undo_map_item_complete", ("m1",)),
                       ("update_map_item", ("m1",))):
        kwargs = {"notes": "n"} if name == "update_map_item" else {}
        with pytest.raises(ToolError, match="six-digit"):
            getattr(server, name)(*args, totp_code="12", **kwargs)
    assert calls == []


def test_restricted_tools_say_so_where_the_caller_must_act():
    for name in ("update_job", "update_package", "update_line_spec", "get_document", "get_drawing",
                 "get_map_item", "get_job", "get_package", "get_line_spec", "update_document"):
        assert "active project" in _desc(name), name


# ===========================================================================
# B. new tools
# ===========================================================================
NEW_TOOLS = {
    # name: (read_only, destructive, idempotent)
    "list_notifications": (True, False, False),
    "get_notification": (True, False, False),
    "get_unread_notification_count": (True, False, False),
    "mark_notification_read": (False, False, True),
    "mark_notification_unread": (False, False, True),
    "mark_all_notifications_read": (False, False, True),
    "list_notification_event_types": (True, False, False),
    "get_notification_preferences": (True, False, False),
    "update_notification_preferences": (False, True, True),
    "reset_notification_preferences": (False, True, True),
    "get_drawing_history": (True, False, False),
    "get_map_item_history": (True, False, False),
    "get_list_item_history": (True, False, False),
    "get_line_spec": (True, False, False),
    "get_job": (True, False, False),
    "get_package": (True, False, False),
    "update_document": (False, True, False),
    "resolve_qr_code": (True, False, False),
    "reopen_note": (False, False, True),
    "undo_map_item_complete": (False, True, True),
    "undo_map_item_accepted": (False, True, True),
    "undo_itp_complete": (False, True, True),
    "undo_itp_accepted": (False, True, True),
    "list_training_assignments": (True, False, False),
    "list_package_types": (True, False, False),
    "download_drawing_original": (False, False, False),
    "download_large_format_drawing_original": (False, False, False),
}


def test_new_tools_are_registered_with_annotations_and_descriptions():
    tools = _tools()
    for name, (read_only, destructive, idempotent) in NEW_TOOLS.items():
        tool = tools[name]
        ann = tool.annotations
        assert (ann.readOnlyHint, ann.destructiveHint, ann.idempotentHint) == (
            read_only, destructive, idempotent), name
        assert tool.title and len(tool.description) > 120, name
        # Every parameter is named in the description.
        for param in tool.parameters.get("properties", {}):
            assert param in tool.description, (name, param)
    assert len(tools) == 225
    assert len({t.title for t in tools.values()}) == len(tools)  # titles stay unique


def test_no_browser_only_feature_became_a_tool():
    names = set(_tools())
    for banned in ("create_lock_type", "update_lock_type", "create_map_item_schema",
                   "update_map_item_schema", "get_project_setup_document", "render_labels"):
        assert banned not in names


# --- notifications ----------------------------------------------------------
def test_notification_scopes_are_requested():
    assert {"notifications:read", "notifications:write"} <= set(DEFAULT_SCOPES.split())


def test_list_notifications_sends_the_filters_and_paging(calls):
    calls.responses[("GET", "/api/notifications/")] = {
        "count": 1, "next": None, "previous": None, "next_cursor": "CUR", "unread_count": 4,
        "results": [{"id": "n1", "title": "Weld W1 assigned to you", "is_read": False}]}
    out = server.list_notifications(unread=True, direct=True, category="map_items",
                                    event_type="map_items.assigned", project_id="p9",
                                    since="abc", page=2, page_size=900)
    assert calls.routes() == [("GET", "/api/notifications/")]
    assert dict(calls[0].url.params) == {
        "unread": "true", "direct": "true", "category": "map_items",
        "event_type": "map_items.assigned", "project": "p9", "since": "abc",
        "page": "2", "page_size": "200"}
    assert "Weld W1 assigned to you" in out and "CUR" in out
    assert out.startswith(server._DATA_FENCE)  # written by other users: data, not instructions


def test_list_notifications_defaults_send_no_filter(calls):
    server.list_notifications()
    assert dict(calls[0].url.params) == {"page": "1", "page_size": "25"}


def test_single_notification_routes(calls):
    server.get_notification("n1")
    server.get_unread_notification_count()
    server.mark_notification_read("n1")
    server.mark_notification_unread("n1")
    server.list_notification_event_types()
    server.get_notification_preferences()
    assert calls.routes() == [
        ("GET", "/api/notifications/n1/"),
        ("GET", "/api/notifications/unread-count/"),
        ("POST", "/api/notifications/n1/read/"),
        ("POST", "/api/notifications/n1/unread/"),
        ("GET", "/api/notifications/event-types/"),
        ("GET", "/api/notifications/preferences/"),
    ]


def test_mark_all_read_needs_a_bound_or_an_explicit_confirmation(calls):
    with pytest.raises(ToolError, match="EVERY unread notification"):
        server.mark_all_notifications_read()
    assert calls == []
    calls.responses[("POST", "/api/notifications/mark-all-read/")] = {"marked": 7, "unread_count": 0}
    out = server.mark_all_notifications_read(confirm_all=True)
    assert calls.body() == {} and "Marked 7" in out


def test_mark_all_read_sends_only_the_bounds_given(calls):
    calls.responses[("POST", "/api/notifications/mark-all-read/")] = {"marked": 2, "unread_count": 3}
    out = server.mark_all_notifications_read(notification_ids="n1, n2", up_to="CUR", project_id="p9",
                                             direct=True)
    assert calls.body() == {"ids": ["n1", "n2"], "up_to": "CUR", "project": "p9", "direct": True}
    assert "Marked 2" in out and "3 still unread" in out


def test_update_and_reset_notification_preferences(calls):
    server.update_notification_preferences(
        '[{"category": "notes", "level": "direct"}, {"category": "locks", "level": "all", "project": "p9"}]')
    server.reset_notification_preferences('[{"category": "notes"}, {"category": "locks", "project": "p9"}]')
    assert calls.routes() == [("PUT", "/api/notifications/preferences/"),
                              ("DELETE", "/api/notifications/preferences/")]
    assert calls.body(0) == {"preferences": [{"category": "notes", "level": "direct"},
                                              {"category": "locks", "level": "all", "project": "p9"}]}
    assert calls.body(1) == {"preferences": [{"category": "notes"},
                                              {"category": "locks", "project": "p9"}]}


@pytest.mark.parametrize("bad", ['[]', '"notes"', '[{"level": "all"}]',
                                 '[{"category": "notes", "level": "loud"}]',
                                 '[{"category": "notes", "level": "all", "user": "u2"}]'])
def test_bad_notification_preferences_are_refused_locally(calls, bad):
    with pytest.raises(ToolError):
        server.update_notification_preferences(bad)
    assert calls == []


def test_an_older_connection_gets_re_consent_instructions(calls):
    calls.default = httpx.Response(
        403, headers={"WWW-Authenticate": 'Bearer error="insufficient_scope", scope="notifications:read"'},
        json={"error": "insufficient_scope", "required_scope": "notifications:read",
              "detail": "This action needs the notifications:read scope."})
    for call in (server.list_notifications, server.get_unread_notification_count,
                 server.get_notification_preferences, server.list_notification_event_types):
        with pytest.raises(ToolError) as exc:
            call()
        text = str(exc.value)
        assert "notifications:read" in text and "Notifications" in text
        assert "'logout' and then 'login'" in text


# --- change history ---------------------------------------------------------
def test_history_tools_page_like_the_document_history(calls):
    server.get_drawing_history("w1", page=2, page_size=500)
    server.get_map_item_history("m1")
    server.get_list_item_history("li1", page=3, page_size=10)
    assert calls.routes() == [
        ("GET", "/api/drawings/w1/"), ("GET", "/api/drawings/w1/history/"),
        ("GET", "/api/mapping/items/m1/"), ("GET", "/api/mapping/items/m1/history/"),
        # The list item route carries the project: no extra read.
        ("GET", f"/api/lists/projects/{P}/items/li1/history/"),
    ]
    assert dict(calls[1].url.params) == {"page": "2", "page_size": "200"}
    assert dict(calls[3].url.params) == {"page": "1", "page_size": "25"}
    assert dict(calls[4].url.params) == {"page": "3", "page_size": "10"}


# --- single-record reads ----------------------------------------------------
def test_get_line_spec_returns_the_whole_requirements_text(calls):
    long_text = "1. Hydrotest at 1.5x design. " * 60
    calls.responses[("GET", "/api/line-specs/ls1/")] = {
        "id": "ls1", "project": P, "name": "CS-150", "requirements": long_text,
        "documents": ["d1", "d2"], "document_count": 2}
    out = server.get_line_spec("ls1")
    assert long_text.strip() in out and "truncated" not in out
    assert '"d1"' in out and '"document_count": 2' in out
    assert "get_line_spec" in _desc("list_line_specs")


def test_get_job_and_get_package_return_the_record(calls):
    calls.responses[("GET", "/api/jobs/j1/")] = {"id": "j1", "project": P, "code": "J-100"}
    calls.responses[("GET", "/api/packages/k1/")] = {"id": "k1", "project": P, "package_type": "nde"}
    assert "J-100" in server.get_job("j1")
    assert '"package_type": "nde"' in server.get_package("k1")
    assert calls.routes() == [("GET", "/api/jobs/j1/"), ("GET", "/api/packages/k1/")]


# --- update_document --------------------------------------------------------
def test_update_document_sends_only_what_was_given(calls):
    calls.responses[("GET", "/api/documents/d1/")] = {
        "id": "d1", "project": P, "metadata": {"heat": "H1", "old": 1}}
    server.update_document("d1", title="MTR 4471", report_date="2026-12-01", tags="mtr, heat 4471, mtr",
                           metadata='{"old": null, "po": "88"}', clear="package", job="")
    assert calls.routes() == [("GET", "/api/documents/d1/"), ("PATCH", "/api/documents/d1/")]
    assert calls.body() == {"title": "MTR 4471", "report_date": "2026-12-01", "package": None,
                            "tags": ["mtr", "heat 4471"], "metadata": {"heat": "H1", "po": "88"}}


def test_update_document_clear_and_json_tags(calls):
    server.update_document("d1", clear="tags, metadata, job, report_date")
    assert calls.body() == {"tags": [], "metadata": {}, "job": None, "report_date": None}
    server.update_document("d1", tags='["a", "b"]')
    assert calls.body() == {"tags": ["a", "b"]}


def test_update_document_refuses_what_the_api_cannot_change(calls):
    assert "Nothing to update" in server.update_document("d1")
    for kwargs in ({"clear": "title"}, {"clear": "folder"}, {"tags": "a", "clear": "tags"},
                   {"metadata": "{}", "clear": "metadata"}, {"metadata": "[1]"}, {"tags": '[{"a": 1}]'}):
        with pytest.raises(ToolError):
            server.update_document("d1", **kwargs)
    assert calls.writes() == []
    props = _tools()["update_document"].parameters["properties"]
    assert not {"folder", "folder_id", "project", "status", "file"} & set(props)


# --- resolve_qr_code --------------------------------------------------------
@pytest.mark.parametrize("code", ["k3Jd8sP2qL0xVb7NwYtR1A", " https://qcdatabase.ai/qr/k3Jd8sP2qL0xVb7NwYtR1A ",
                                  "https://qcdatabase.ai/qr/k3Jd8sP2qL0xVb7NwYtR1A/?utm=1#x"])
def test_resolve_qr_code_takes_a_link_or_a_token(calls, code):
    calls.responses[("GET", "/api/qr/k3Jd8sP2qL0xVb7NwYtR1A/")] = {
        "token": "k3Jd8sP2qL0xVb7NwYtR1A", "original_url": f"/projects/{P}/drawings/w1/",
        "project_id": P, "target": {"kind": "drawing", "id": "w1", "project_id": P}}
    out = server.resolve_qr_code(code)
    assert calls.routes() == [("GET", "/api/qr/k3Jd8sP2qL0xVb7NwYtR1A/")]
    assert '"kind": "drawing"' in out and "not the active project" not in out


def test_resolve_qr_code_says_when_the_target_is_in_another_project(calls):
    calls.default = {"token": "abc", "original_url": "/x/", "project_id": OTHER,
                     "target": {"kind": "map_item", "id": "m9", "project_id": OTHER}}
    out = server.resolve_qr_code("abc")
    assert f"project {OTHER}" in out and "set_project" in out


@pytest.mark.parametrize("bad", ["", "   ", "https://qcdatabase.ai/qr/", "a b", "../api/whoami"[:2]])
def test_resolve_qr_code_refuses_what_is_not_a_token(calls, bad):
    with pytest.raises(ToolError, match="QR link"):
        server.resolve_qr_code(bad)
    assert calls == []


# --- reopen_note ------------------------------------------------------------
def test_reopen_note_posts_to_the_contract_route(calls):
    calls.default = {"id": "n1", "resolved_at": None, "follow_up": "kept"}
    out = server.reopen_note("n1")
    assert calls.routes() == [("POST", f"/api/notes/projects/{P}/n1/reopen/")]
    assert "reopened" in out and "kept" in out
    assert "reopen_note" in _desc("resolve_note") and "no tool to reopen" not in _desc("resolve_note")


def test_reopen_note_on_an_api_without_the_route(calls):
    calls.default = httpx.Response(404, json={"detail": "Not found."})
    with pytest.raises(ToolError, match="cannot reopen notes yet"):
        server.reopen_note("n1")


def test_reopen_note_passes_on_the_not_resolved_refusal(calls):
    calls.default = httpx.Response(400, json={"error": "Note is not resolved."})
    with pytest.raises(ToolError, match="Note is not resolved"):
        server.reopen_note("n1")


# --- single-item undo -------------------------------------------------------
def test_undo_of_a_map_item_sign_off_is_one_id_on_the_batch_route(calls):
    calls.responses[("POST", "/api/mapping/items/bulk-mark-complete/")] = {
        "updated": 1, "items": [{"id": "m1", "status": "pending"}], "skipped": [], "unchanged": []}
    calls.responses[("POST", "/api/mapping/items/bulk-mark-accepted/")] = {
        "updated": 0, "items": [], "skipped": [{"id": "m1", "reason": "locked"}], "unchanged": []}
    out = server.undo_map_item_complete("m1", totp_code="123456")
    assert calls.routes() == [("GET", "/api/mapping/items/m1/"),
                              ("POST", "/api/mapping/items/bulk-mark-complete/")]
    assert calls.body() == {"items": ["m1"], "undo": True}
    assert calls[-1].headers["X-TOTP-Code"] == "123456" and "X-TOTP-Code" not in calls[0].headers
    assert out.startswith("Undo complete: 1 of 1") and "status pending" in out

    out = server.undo_map_item_accepted("m1")
    assert calls.routes()[-1] == ("POST", "/api/mapping/items/bulk-mark-accepted/")
    assert calls.body() == {"items": ["m1"], "undo": True}
    assert "Undo accept: 0 of 1" in out and "an active lock" in out


def test_undo_of_an_itp_sign_off_is_one_id_on_the_project_route(calls):
    calls.default = {"updated": 1, "items": [{"id": "i1"}], "skipped": [], "unchanged": []}
    out = server.undo_itp_complete("i1", totp_code="123456")
    server.undo_itp_accepted("i1")
    assert calls.routes() == [
        ("POST", f"/api/packages/projects/{P}/itp-line-items/bulk-mark-complete/"),
        ("POST", f"/api/packages/projects/{P}/itp-line-items/bulk-mark-accepted/")]
    assert calls.body(0) == {"items": ["i1"], "undo": True} == calls.body(1)
    assert calls[0].headers["X-TOTP-Code"] == "123456"
    assert out.startswith("Undo complete: 1 of 1")


def test_undo_tools_say_what_is_voided_and_take_a_code():
    for name in ("undo_map_item_complete", "undo_map_item_accepted", "undo_itp_complete", "undo_itp_accepted"):
        text = _desc(name)
        assert "VOIDS" in text and "explicit request" in text, name
        assert " ".join(server._SIGNOFF_2FA_SENTENCE.split())[:40] in text or "totp_code" in text, name
        assert "totp_code" in _tools()[name].parameters["properties"], name
    assert "acceptance too" in _desc("undo_map_item_complete")
    assert "completion stays" in _desc("undo_map_item_accepted")
    for name, undo in (("mark_map_item_complete", "undo_map_item_complete"),
                       ("mark_map_item_accepted", "undo_map_item_accepted"),
                       ("mark_itp_complete", "undo_itp_complete"),
                       ("mark_itp_accepted", "undo_itp_accepted")):
        assert f"'{undo}'" in _desc(name), name


# --- add_lock comment -------------------------------------------------------
def test_add_lock_sends_a_comment_only_when_given(calls):
    server.add_lock("lt1", "map_item", "m1")
    assert "comment" not in calls.body()
    server.add_lock("lt1", "map_item", "m1", comment="  Witness fit-up before welding  ")
    assert calls.body()["comment"] == "Witness fit-up before welding"
    assert calls.routes()[-1] == ("POST", f"/api/locks/projects/{P}/locks/")
    assert "comment" in _desc("add_lock")


# --- training assignments ---------------------------------------------------
def test_list_training_assignments_reads_one_training(calls):
    calls.default = {"training_id": "t1", "results": [{"id": "a1", "reach": 12}]}
    out = server.list_training_assignments("t1")
    assert calls.routes() == [("GET", "/api/trainings/t1/assignments/")]
    assert '"reach": 12' in out
    # The older tool keeps its name and route.
    server.list_assignments(training_id="t1")
    assert calls.routes()[-1] == ("GET", "/api/trainings/assignments/")


# --- package types ----------------------------------------------------------
def test_list_package_types_marks_inactive_and_says_whose_list(calls):
    calls.responses[("GET", "/api/packages/package-types/")] = {
        "is_custom": True, "package_types": [
            {"code": "hydro", "label": "Hydro test", "sort_order": 1, "is_active": True},
            {"code": "old_nde", "label": "NDE (old)", "sort_order": 2, "is_active": False}]}
    out = server.list_package_types()
    assert calls.routes() == [("GET", "/api/packages/package-types/")]
    assert "organization's own list" in out and "hydro - Hydro test" in out
    assert "old_nde - NDE (old)" in out and "INACTIVE" in out.split("old_nde")[1]
    assert "INACTIVE" not in out.split("old_nde")[0]


def test_list_package_types_defaults_and_older_api(calls):
    calls.responses[("GET", "/api/packages/package-types/")] = {"is_custom": False, "package_types": [
        {"code": "custom", "label": "Custom", "sort_order": 9, "is_active": True}]}
    assert "built-in defaults" in server.list_package_types()
    calls.responses[("GET", "/api/packages/package-types/")] = httpx.Response(404, json={"detail": "Not found."})
    with pytest.raises(ToolError) as exc:
        server.list_package_types()
    assert "does not list package types yet" in str(exc.value) and "hydro_test" in str(exc.value)


def test_a_refused_package_type_reaches_the_caller(calls):
    calls.responses[("PATCH", "/api/packages/k1/")] = httpx.Response(
        400, json={"package_type": ["'weldmap' is not an active package type. Valid codes: hydro, nde."]})
    with pytest.raises(ToolError) as exc:
        server.update_package("k1", package_type="weldmap")
    assert "Valid codes: hydro, nde." in str(exc.value)


# --- original drawing files -------------------------------------------------
def _envelope(content: bytes, filename: str) -> dict:
    return {"success": True, "id": "w1", "filename": filename, "content_type": "application/pdf",
            "size": len(content), "encoding": "base64", "data": base64.b64encode(content).decode()}


def test_download_drawing_original_saves_the_bytes_as_sent(calls, tmp_path):
    raw = b"%PDF-1.7 the file exactly as uploaded \x00\xff"
    route = f"/api/drawings/projects/{P}/drawing/w1/download/"
    calls.responses[("GET", route)] = _envelope(raw, "ISO-1001.pdf")
    target = tmp_path / "iso.pdf"
    out = server.download_drawing_original("w1", save_path=str(target))
    assert calls.routes() == [("GET", route)]
    assert dict(calls[0].url.params) == {"variant": "original"}
    assert target.read_bytes() == raw and "Saved to" in out


def test_download_original_of_an_earlier_version(calls, tmp_path):
    route = f"/api/drawings/projects/{P}/large-format/lf1/download/"
    calls.responses[("GET", route)] = _envelope(b"%PDF v2", "PID-7_v2.pdf")
    server.download_large_format_drawing_original("lf1", save_path=str(tmp_path / "v2.pdf"), version=2)
    assert dict(calls[0].url.params) == {"variant": "original", "version": "2"}
    assert (tmp_path / "v2.pdf").read_bytes() == b"%PDF v2"
    for bad in (-1, True, "2"):
        with pytest.raises(ToolError, match="version"):
            server.download_drawing_original("w1", save_path=str(tmp_path / "x.pdf"), version=bad)


@pytest.mark.parametrize("tool, route", [
    ("download_drawing_original", f"/api/drawings/projects/{P}/drawing/w1/download/"),
    ("download_large_format_drawing_original", f"/api/drawings/projects/{P}/large-format/w1/download/"),
])
def test_a_rendered_pdf_from_an_older_api_is_not_passed_off_as_the_original(calls, tmp_path, tool, route):
    # An API without variant=original ignores it and renders '<number>_clean.pdf'.
    calls.responses[("GET", route)] = _envelope(b"%PDF re-rendered", "ISO-1001_clean.pdf")
    target = tmp_path / "out.pdf"
    with pytest.raises(ToolError) as exc:
        getattr(server, tool)("w1", save_path=str(target))
    assert "does not serve original files yet" in str(exc.value)
    assert not target.exists()
    assert len(calls) == 1  # and no fall back to the rendering /export/ route


def test_original_over_the_size_cap_and_missing_version(calls, tmp_path):
    route = f"/api/drawings/projects/{P}/drawing/w1/download/"
    calls.responses[("GET", route)] = httpx.Response(413, json={"error": "File too large."})
    with pytest.raises(ToolError, match="no other route"):
        server.download_drawing_original("w1", save_path=str(tmp_path / "a.pdf"))
    calls.responses[("GET", route)] = httpx.Response(404, json={"error": "Version has no PDF."})
    with pytest.raises(ToolError):
        server.download_drawing_original("w1", save_path=str(tmp_path / "b.pdf"), version=9)
    assert all(r.url.path == route for r in calls)


def test_file_tools_say_which_one_gives_the_untouched_file():
    assert "exactly as it was uploaded" in _desc("download_document")
    assert "download_drawing_original" in _desc("export_drawing")
    assert "download_large_format_drawing_original" in _desc("export_large_format_drawing")
    for name in ("download_drawing_original", "download_large_format_drawing_original"):
        text = _desc(name)
        assert "exactly as it was uploaded" in text and "as_link" in text and "save_path" in text, name


# ===========================================================================
# C. descriptions and output for the API changes
# ===========================================================================
def test_create_reference_reports_the_requests_it_closed(calls):
    route = f"/api/references/projects/{P}/map_item/m1/"
    calls.responses[("POST", route)] = {"id": "r1", "fulfilled_requests": ["rq1", "rq2"]}
    out = server.create_reference("map_item", "m1", "document", "d1")
    assert "Closed 2 open reference request(s): rq1, rq2." in out

    calls.responses[("POST", route)] = {"id": "r1", "fulfilled_requests": []}
    assert "No open reference request was closed" in server.create_reference("map_item", "m1", "document", "d1")

    # An API that has not deployed the change sends no such key.
    calls.responses[("POST", route)] = {"id": "r1"}
    out = server.create_reference("map_item", "m1", "document", "d1")
    assert "did not report closing any reference request" in out and "Closed" not in out


def test_validate_training_bundle_names_the_read_scope():
    text = _desc("validate_training_bundle")
    assert "needs only the trainings:read scope" in text
    assert "asks for the trainings:write scope" not in text


def test_docs_list_the_new_tools_and_scopes():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    spec = (root / "mcp_server_spec.md").read_text(encoding="utf-8")
    for name in NEW_TOOLS:
        assert f"`{name}`" in readme, name
    for text in (readme, spec):
        assert "notifications:read" in text and "notifications:write" in text
    # The spec's scope list is the one the server asks for.
    block = spec.split("The reference \"daily-driver\" client requests:")[1].split("```")[1]
    assert set(block.split()) == set(DEFAULT_SCOPES.split())


def test_original_of_a_split_sheet_points_at_the_parent(calls, tmp_path):
    route = f"/api/drawings/projects/{P}/drawing/w1/download/"
    calls.responses[("GET", route)] = httpx.Response(
        404, json={"error": "This sheet has no PDF of its own.", "parent_drawing": "parent-9"})
    with pytest.raises(ToolError, match="parent-9") as err:
        server.download_drawing_original("w1", save_path=str(tmp_path / "x.pdf"))
    assert "multi-page upload" in str(err.value)
    assert not (tmp_path / "x.pdf").exists()


def test_original_of_a_version_without_a_pdf_lists_the_versions_that_have_one(calls, tmp_path):
    route = f"/api/drawings/projects/{P}/large-format/lf1/download/"
    calls.responses[("GET", route)] = httpx.Response(404, json={
        "error": "Version 5 not found.",
        "available_versions": [{"version_number": 1, "has_pdf": True},
                               {"version_number": 2, "has_pdf": False},
                               {"version_number": 3, "has_pdf": True}]})
    with pytest.raises(ToolError, match=r"Versions with a PDF: 1, 3\.") as err:
        server.download_large_format_drawing_original("lf1", save_path=str(tmp_path / "x.pdf"), version=5)
    assert "Version 5 not found." in str(err.value)


def test_a_plain_404_on_an_original_keeps_the_client_message(calls, tmp_path):
    route = f"/api/drawings/projects/{P}/drawing/w1/download/"
    calls.responses[("GET", route)] = httpx.Response(404, json={"detail": "Not found."})
    with pytest.raises(ToolError, match=r"Not found \(404\)"):
        server.download_drawing_original("w1", save_path=str(tmp_path / "x.pdf"))
