"""Audit of the shippers / references / QR / search tools against the API
(qcdatabase.ai at Dec 2026): the descriptions say what the API really does.

No live API calls: the HTTP client is faked with httpx.MockTransport.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from qcdatabase_mcp import server
from qcdatabase_mcp.client import QCClient


class _Store:
    def get_active_project(self):
        return {"id": "p1", "name": "P"}

    def clear_token(self):
        pass


@pytest.fixture
def calls(monkeypatch):
    seen = []
    responses: dict[tuple[str, str], object] = {}

    def handler(request: httpx.Request):
        request.read()
        seen.append(request)
        body = responses.get((request.method, request.url.path), [])
        return httpx.Response(204 if request.method == "DELETE" else 200,
                              json=None if request.method == "DELETE" else body)

    http = httpx.Client(base_url="https://qc.test", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(server, "client", lambda: QCClient(store=_Store(), access_token="tok", http=http))
    monkeypatch.setattr(server, "require_project", lambda: "p1")
    return seen, responses


def _tools():
    return {t.name: t for t in asyncio.run(server.mcp.list_tools())}


def _flat(text: str) -> str:
    return " ".join(text.split())


# --- shipper types and locations are soft-deleted; shippers keep them -------------------------
@pytest.mark.parametrize("tool", ["delete_shipper_type", "delete_shipper_location"])
def test_settings_deletes_are_described_as_soft(tool):
    doc = _flat(getattr(server, tool).__doc__)
    assert "SOFT delete" in doc
    assert "keep it" in doc
    assert "real delete" not in doc and "typeless" not in doc and "no location" not in doc
    assert _tools()[tool].annotations.destructiveHint


def test_settings_delete_results_say_soft(calls):
    out = server.delete_shipper_type("t1")
    assert "soft-deleted" in out and "keep it" in out
    out = server.delete_shipper_location("l1")
    assert "soft-deleted" in out and "keep it" in out
    seen, _ = calls
    assert [(r.method, r.url.path) for r in seen] == [
        ("DELETE", "/api/shippers/projects/p1/types/t1/"),
        ("DELETE", "/api/shippers/projects/p1/locations/l1/"),
    ]


def test_type_and_location_lists_mention_deleted_ones():
    assert "Deleted types are not listed" in _flat(server.list_shipper_types.__doc__)
    assert "Deleted locations are not listed" in _flat(server.list_shipper_locations.__doc__)


# --- scopes -------------------------------------------------------------------------------------
def test_shipper_write_tools_name_their_scope():
    for name in ("create_shipper", "update_shipper", "set_shipper_status", "add_shipper_line_items",
                 "update_shipper_line_item", "remove_shipper_line_item", "unlock_shipper",
                 "confirm_shipper_checklist_item", "unconfirm_shipper_checklist_item",
                 "receive_shipper_line_item", "unreceive_shipper_line_item",
                 "add_shipper_line_item_note", "remove_shipper_line_item_note",
                 "reorder_shipper_line_items", "audit_shipper", "create_shipper_type",
                 "update_shipper_type", "delete_shipper_type", "create_shipper_location",
                 "update_shipper_location", "delete_shipper_location"):
        assert "shippers:write" in getattr(server, name).__doc__, name
    assert "shippers:read" in server.export_shipper_pdf.__doc__
    assert "qr:write" in server.generate_qr_code.__doc__


# --- references ---------------------------------------------------------------------------------
def test_create_reference_says_it_closes_matching_requests():
    # Owner decision (Dec 2026): creating a reference over the API closes the
    # matching open requests, as the web app does. An API without the change
    # reports none, and the description says so.
    doc = _flat(server.create_reference.__doc__)
    assert "closes (marks fulfilled) the open reference requests" in doc
    assert "does not have this change yet reports none" in doc


def test_list_references_accepts_a_drawing_source(calls):
    assert "drawing" in server.list_references.__doc__
    server.list_references("drawing", "d1")
    seen, _ = calls
    assert seen[0].url.path == "/api/references/projects/p1/drawing/d1/"


def test_turnover_report_points_to_create_reference(calls):
    seen, responses = calls
    responses[("GET", "/api/references/projects/p1/reference-requests/")] = [
        {"id": "r1", "name": "MTR for W1", "assigned_to_name": "Ann"}]
    out = server.turnover_report()
    assert "close items out" not in out
    assert "reports which open requests that closed" in _flat(out)
    assert "turnover-ready" not in out


def test_turnover_report_when_nothing_is_open(calls):
    out = server.turnover_report()
    assert "No open reference requests" in out


# --- other wording --------------------------------------------------------------------------------
def test_unconfirm_text_is_about_clearing():
    doc = _flat(server.unconfirm_shipper_checklist_item.__doc__)
    assert "clearing a different item" in doc and "confirming a different item" not in doc


def test_qr_code_is_idempotent_and_documented():
    tool = _tools()["generate_qr_code"]
    assert tool.annotations.idempotentHint and not tool.annotations.readOnlyHint
    assert "existing code" in _flat(server.generate_qr_code.__doc__)


def test_semantic_search_mentions_the_text_fallback():
    assert "plain text match" in _flat(server.semantic_search.__doc__)
