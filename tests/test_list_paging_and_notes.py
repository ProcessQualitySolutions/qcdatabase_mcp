"""#45: list_documents, list_drawings and list_map_items answer with one page
of short rows unless asked for more. #44: list_notes shows the caller's own
private notes, and says whether each note is open or resolved.

The HTTP client is faked with httpx.MockTransport. No live API calls.
"""
import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from qcdatabase_mcp import server
from qcdatabase_mcp.client import QCClient


class _Store:
    def get_active_project(self):
        return {"id": "p1", "name": "P"}

    def clear_token(self, **_):
        pass


class _Calls(list):
    def __init__(self):
        super().__init__()
        self.responses: dict[tuple[str, str], object] = {}

    def routes(self):
        return [(r.method, r.url.path) for r in self]


@pytest.fixture
def calls(monkeypatch):
    seen = _Calls()

    def handler(request: httpx.Request):
        request.read()
        seen.append(request)
        body = seen.responses.get((request.method, request.url.path), {})
        if callable(body):
            body = body(request)
        return httpx.Response(200, json=body)

    http = httpx.Client(base_url="https://qc.test", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(server, "client", lambda: QCClient(store=_Store(), access_token="tok", http=http))
    return seen


def _document(n):
    return {"id": f"d{n}", "title": f"MTR {n}", "file_name": f"mtr{n}.pdf", "status": "ready",
            "folder_name": "MTRs", "updated_at": "2026-11-20T10:00:00Z",
            "extracted_data": {"heat_number": f"H{n}", "chemistry": "C 0.2 " * 200},
            "metadata": {"vendor": "Acme"}}


def _paged(make, total):
    def respond(request):
        page = int(request.url.params.get("page", "1"))
        rows = [make(n) for n in range((page - 1) * 25, min(page * 25, total))]
        nxt = f"https://qc.test{request.url.path}?page={page + 1}" if page * 25 < total else None
        return {"count": total, "next": nxt, "previous": None, "results": rows}
    return respond


# ---------------------------------------------------------------------------
# #45 paging and short rows
# ---------------------------------------------------------------------------
def test_documents_default_is_one_page_of_short_rows(calls):
    calls.responses[("GET", "/api/documents/")] = _paged(_document, 44)
    out = server.list_documents()
    # One request, for the first page only.
    assert len(calls) == 1 and calls[0].url.params["page"] == "1"
    assert "(25 shown of 44, page 1)" in out
    assert "1. MTR 0 [ready]" in out and "id: d0" in out and "file_name: mtr0.pdf" in out
    assert "folder_name: MTRs" in out
    # The large fields are left out of a short row.
    assert "extracted_data" not in out and "chemistry" not in out
    assert "pass page=2" in out and "page=0 for every record" in out
    assert "detail=True" in out and "'get_document'" in out
    assert len(out) < 6000


def test_documents_next_page_and_last_page(calls):
    calls.responses[("GET", "/api/documents/")] = _paged(_document, 44)
    out = server.list_documents(page=2)
    assert calls[0].url.params["page"] == "2"
    assert "(19 shown of 44, page 2)" in out and "1. MTR 25 [ready]" in out
    assert "pass page=3" not in out


def test_detail_gives_every_field(calls):
    calls.responses[("GET", "/api/documents/")] = _paged(_document, 3)
    out = server.list_documents(detail=True)
    assert "(3 found)" in out
    assert "extracted_data" in out and "heat_number" in out and "vendor" in out
    assert "These are short rows" not in out


def test_page_zero_is_every_record_as_before(calls):
    calls.responses[("GET", "/api/documents/")] = _paged(_document, 44)
    out = server.list_documents(page=0)
    assert len(calls) == 2  # both pages were followed
    assert "(44 found)" in out and "MTR 43" in out


def test_a_bad_page_is_refused_before_any_request(calls):
    for bad in (-1, True):
        with pytest.raises(ToolError, match="page starts at 1"):
            server.list_documents(page=bad)
    assert calls == []


def test_an_empty_list_and_a_page_past_the_end(calls):
    calls.responses[("GET", "/api/documents/")] = {"count": 0, "next": None, "results": []}
    assert server.list_documents() == "Documents:\nNothing found."
    assert server.list_documents(page=4) == "Documents:\nNo records on page 4."


def test_drawings_and_map_items_page_the_same_way(calls):
    def drawing(n):
        return {"id": f"dw{n}", "drawing_number": f"ISO-{n:03d}", "title": f"Line {n}", "revision": "2",
                "status": "ready", "drawing_type": "isometric", "extracted_data": {"bom": ["x"] * 50}}

    def item(n):
        return {"id": f"m{n}", "label": f"W{n}", "status": "accepted", "schema_name": "Weld",
                "drawing": "dw1", "x_position": 10, "y_position": 20, "data": {"welder": "A12"}}

    calls.responses[("GET", "/api/drawings/")] = _paged(drawing, 60)
    calls.responses[("GET", "/api/mapping/items/")] = _paged(item, 30)
    out = server.list_drawings()
    assert "(25 shown of 60, page 1)" in out and "1. Line 0 [ready]" in out
    assert "drawing_number: ISO-000" in out and "revision: 2" in out and "extracted_data" not in out
    assert "'get_drawing'" in out
    out = server.list_map_items(schema_id="s1", page=2)
    assert dict(calls[-1].url.params) == {"page": "2", "project": "p1", "schema": "s1"}
    assert "(5 shown of 30, page 2)" in out and "schema_name: Weld" in out and "x_position: 10" in out
    assert "welder" not in out and "'get_map_item'" in out
    assert "welder" in server.list_map_items(detail=True)


def test_an_endpoint_that_does_not_page_is_cut_here(calls):
    calls.responses[("GET", "/api/drawings/")] = [{"id": f"dw{n}", "drawing_number": f"ISO-{n}"} for n in range(30)]
    out = server.list_drawings()
    assert "(25 shown of 30, page 1)" in out and "pass page=2" in out
    out = server.list_drawings(page=2)
    assert "(5 shown of 30, page 2)" in out and "1. ISO-25" in out


def test_the_schemas_offer_page_and_detail():
    tools = {t.name: t for t in server.mcp._tool_manager.list_tools()}
    for name in ("list_documents", "list_drawings", "list_map_items"):
        properties = tools[name].parameters["properties"]
        assert properties["page"]["default"] == 1, name
        assert properties["detail"]["default"] is False, name
        assert "page=0" in tools[name].description, name


# ---------------------------------------------------------------------------
# #44 the caller's own private notes
# ---------------------------------------------------------------------------
PUBLIC = {"id": "n1", "content": "Flange face damaged", "is_private": False, "is_resolved": False,
          "author_name": "Ana", "created_at": "2026-11-20T10:00:00Z"}
PUBLIC_MINE = {"id": "n2", "content": "Rechecked torque", "is_private": False, "is_resolved": True,
               "author_name": "Me", "created_at": "2026-11-22T10:00:00Z", "resolved_at": "2026-11-23T08:00:00Z"}
PRIVATE_MINE = {"id": "n3", "content": "Ask about heat H7", "is_private": True, "is_resolved": False,
                "author_name": "Me", "created_at": "2026-11-23T10:00:00Z"}


def test_list_notes_includes_my_private_notes_once(calls):
    calls.responses[("GET", "/api/notes/projects/p1/feed/")] = {"notes": [PUBLIC_MINE, PUBLIC]}
    calls.responses[("GET", "/api/notes/projects/p1/mine/")] = {"notes": [PRIVATE_MINE, PUBLIC_MINE]}
    out = server.list_notes()
    assert sorted(calls.routes()) == [("GET", "/api/notes/projects/p1/feed/"), ("GET", "/api/notes/projects/p1/mine/")]
    assert "(3 found)" in out
    # Newest first, each marked open or resolved, the private one marked.
    assert out.index("Ask about heat H7 [open, private]") < out.index("Rechecked torque [resolved]") \
        < out.index("Flange face damaged [open]")
    assert out.count("Rechecked torque [") == 1


def test_list_notes_status_goes_to_both_lists(calls):
    calls.responses[("GET", "/api/notes/projects/p1/feed/")] = {"notes": [PUBLIC]}
    calls.responses[("GET", "/api/notes/projects/p1/mine/")] = {"notes": [PRIVATE_MINE]}
    server.list_notes(status="open")
    assert all(dict(r.url.params) == {"status": "open"} for r in calls)
    calls.clear()
    server.list_notes(status="all")
    assert all(dict(r.url.params) == {} for r in calls)


def test_mine_only(calls):
    calls.responses[("GET", "/api/notes/projects/p1/mine/")] = {"notes": [PRIVATE_MINE, PUBLIC_MINE]}
    out = server.list_notes(mine_only=True)
    assert calls.routes() == [("GET", "/api/notes/projects/p1/mine/")]
    assert "(2 found)" in out and "Flange face damaged" not in out


def test_no_notes(calls):
    calls.responses[("GET", "/api/notes/projects/p1/feed/")] = {"notes": []}
    calls.responses[("GET", "/api/notes/projects/p1/mine/")] = {"notes": []}
    assert server.list_notes() == "Notes:\nNothing found."


def test_the_description_says_whose_private_notes_are_listed():
    tools = {t.name: t for t in server.mcp._tool_manager.list_tools()}
    text = tools["list_notes"].description
    # Corrected in the audit: /mine/ also returns notes assigned to the caller.
    assert "private notes you wrote or were assigned" in text and "no other private note" in text
