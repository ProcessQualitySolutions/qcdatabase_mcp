"""Audit of the tools from upload_drawing to delete_lock against the API.

The API silently ignores a filter value it does not know: an export variant it
has no renderer for comes back as the clean PDF, and a notes or locks status it
does not recognise lists everything. Those values are refused (or normalised)
here before a request is made. The descriptions state what the API does.

The HTTP client is faked with httpx.MockTransport. No live API calls.
"""
import asyncio

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError
from mcp.shared.memory import create_connected_server_and_client_session

from qcdatabase_mcp import server
from qcdatabase_mcp.client import QCClient


class _Store:
    def get_active_project(self):
        return {"id": "p1", "name": "P"}

    def clear_token(self, **_):
        pass


@pytest.fixture
def calls(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request):
        request.read()
        seen.append(request)
        return httpx.Response(200, json={"notes": []} if "/notes/" in request.url.path else [])

    http = httpx.Client(base_url="https://qc.test", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(server, "client", lambda: QCClient(store=_Store(), access_token="tok", http=http))
    return seen


def _tools():
    async def run():
        async with create_connected_server_and_client_session(server.mcp) as session:
            return await session.list_tools()

    return {tool.name: tool for tool in asyncio.run(run()).tools}


@pytest.fixture(scope="module")
def tools():
    return _tools()


def _desc(tools, name):
    return " ".join(tools[name].description.split())


# --- filter values the API would silently ignore -------------------------------
@pytest.mark.parametrize("tool, args", [
    ("export_drawing", ("dr-1", "", "flagged")),
    ("export_drawing", ("dr-1", "", "mapp")),
    ("export_large_format_drawing", ("lfd-1", "", "map")),
])
def test_export_refuses_a_variant_the_api_would_render_as_clean(calls, tool, args):
    with pytest.raises(ToolError, match="variant must be one of"):
        getattr(server, tool)(*args)
    assert calls == []


def test_export_variant_is_normalised_before_it_is_sent(calls, monkeypatch):
    sent = {}

    def fake(b64_path, export_path, save_path, fallback_name, as_link=False, **params):
        sent.update(params, name=fallback_name)
        return "ok"

    monkeypatch.setattr(server, "_download_file", fake)
    server.export_drawing("dr-1", variant=" MAP ")
    assert sent["variant"] == "map" and sent["name"] == "drawing-dr-1-map.pdf"
    server.export_large_format_drawing("lfd-1", variant="")
    assert sent["variant"] == "clean" and sent["name"] == "large-format-lfd-1-clean.pdf"


def test_list_notes_status_is_lower_cased_and_checked(calls):
    server.list_notes(status="Open")
    assert [r.url.params.get("status") for r in calls] == ["open", "open"]
    calls.clear()
    with pytest.raises(ToolError, match="status must be one of all, open, resolved"):
        server.list_notes(status="closed")
    assert calls == []


def test_list_locks_status_is_lower_cased_and_checked(calls):
    server.list_locks(status="Locked")
    assert calls[-1].url.params.get("status") == "locked"
    calls.clear()
    with pytest.raises(ToolError, match="status must be one of all, locked, unlocked"):
        server.list_locks(status="open")
    assert calls == []
    server.list_locks()
    assert "status" not in calls[-1].url.params


# --- annotations ------------------------------------------------------------------
def test_tools_that_overwrite_are_marked_destructive(tools):
    # mode=replace archives a drawing and its sign-offs; a blank argument of
    # assign_lock clears that part of the assignment.
    for name in ("upload_zipmap", "assign_lock"):
        ann = tools[name].annotations
        assert ann.destructiveHint is True and ann.readOnlyHint is False, name
    assert tools["assign_lock"].annotations.idempotentHint is True


# --- descriptions say what the API does -----------------------------------------
@pytest.mark.parametrize("name, phrases", [
    ("upload_drawing", ["PDF only", "AI extraction", "unsorted"]),
    ("upload_large_format_drawing", ["split into one sheet per page"]),
    ("upload_drawing_version", ["multi-page PDF is rejected", "extracted data is cleared",
                                "human-audit sign-off"]),
    ("upload_large_format_drawing_version", ["multi-page PDF is rejected", "extracted data is cleared"]),
    ("export_large_format_drawing", ["package-flag markups"]),
    ("list_map_items", ["in_progress", "label and the notes", "archived drawing or package"]),
    ("create_map_item", ["nearest edge", "starts out locked"]),
    ("update_map_item", ["changing its label", "changing its notes"]),
    ("bulk_create_map_items", ["bim_component_id", "is IGNORED here"]),
    ("bulk_update_map_items", ["edit notes", "filling a blank field keeps it"]),
    ("mark_map_item_complete", ["RE-STAMPS", "open reference request"]),
    ("mark_map_item_accepted", ["re-stamps the acceptance"]),
    ("bulk_mark_map_items_complete", ["the call fails with the reason instead"]),
    ("bulk_mark_map_items_accepted", ["the call fails with the reason instead"]),
    ("add_map_item_repair", ["never drawn on the map"]),
    ("upload_zipmap", ["permission to archive drawings", "32 MB"]),
    ("submit_fillable_template", ["defaults to the uploaded file's own name", "NEW VERSION",
                                  "AI extraction runs"]),
    ("update_form_submission", ["REPLACES the submission's whole data"]),
    ("complete_form_submission", ["already completed is rejected"]),
    ("list_notes", ["wrote or were assigned"]),
    ("resolve_note", ["follow-up", "re-stamps"]),
    ("create_itp_line_item", ["YYYY-MM-DD", "until a photo is attached"]),
    ("update_itp_line_item", ["cannot empty a field", "active lock"]),
    ("mark_itp_complete", ["RE-STAMPS", "required photo"]),
    ("mark_itp_accepted", ["re-stamps the acceptance"]),
    ("bulk_mark_itp_complete", ["never re-signs", "the call fails with the reason instead"]),
    ("bulk_mark_itp_accepted", ["the call fails with the reason instead"]),
    ("add_lock", ["NOBODY can turn it in"]),
    ("assign_lock", ["can_reassign"]),
])
def test_descriptions_state_the_api_behaviour(tools, name, phrases):
    text = _desc(tools, name)
    for phrase in phrases:
        assert phrase in text, (name, phrase)


def test_descriptions_dropped_the_wrong_claims(tools):
    assert "nobody else's private notes" not in _desc(tools, "list_notes")
    assert "regular users CANNOT" not in _desc(tools, "add_lock")
    assert "flagged overlay" not in _desc(tools, "export_large_format_drawing")
