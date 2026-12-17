"""Distinguish pagination boundaries, malformed routes and missing records."""

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from qcdatabase_mcp import server
from qcdatabase_mcp.client import APIError, QCClient


@pytest.fixture
def respond(monkeypatch, request):
    class Store:
        def get_active_project(self):
            return {"id": "project"}

    def install(status, **body):
        transport = httpx.MockTransport(lambda request: httpx.Response(status, **body))
        http = httpx.Client(base_url="https://qc.test", transport=transport)
        request.addfinalizer(http.close)
        client = QCClient(store=Store(), access_token="test", http=http)
        monkeypatch.setattr(server, "client", lambda: client)
        return client

    return install


@pytest.mark.parametrize("tool,page", [
    (server.list_drawings, 4), (server.list_documents, 99), (server.list_map_items, 999),
])
def test_page_past_end_is_normal_result(respond, tool, page):
    respond(404, json={"detail": "Invalid page."})
    assert tool(page=page).endswith(f"No records on page {page}.")


@pytest.mark.parametrize("page,status,detail", [
    (1, 404, "Invalid page."), (0, 404, "Invalid page."),
    (4, 400, "Invalid page."), (4, 404, "Project not found."),
    (4, 404, "Invalid page template."), (4, 500, "Invalid page."),
])
def test_unrelated_errors_still_surface(respond, page, status, detail):
    respond(status, json={"detail": detail})
    with pytest.raises(ToolError) as error:
        server.list_drawings(page=page)
    assert str(status) in str(error.value)
    assert detail.rstrip(".") in str(error.value)


@pytest.mark.parametrize("tool,args", [
    (server.resolve_note, ("bad",)), (server.reopen_note, ("bad",)),
    (server.get_lock, ("bad",)), (server.get_itp_line_item, ("bad",)),
    (server.list_references, ("itp_line_item", "bad")),
    (server.get_form_submission, ("bad",)), (server.list_list_items, ("bad",)),
    (server.download_document, ("bad",)), (server.get_drawing_image, ("bad",)),
    (server.get_shipper, ("bad",)),
])
def test_html_404_is_clean_tool_error(respond, tool, args):
    respond(404, html="<!DOCTYPE html><html><title>Page Not Found</title></html>")
    with pytest.raises(ToolError) as error:
        tool(*args)
    text = str(error.value)
    assert "404" in text and "UUID" in text and "<" not in text


def test_mislabelled_html_is_not_an_empty_page(respond):
    respond(404, text="\ufeff \n<HTML>Invalid page.</HTML>")
    with pytest.raises(ToolError, match="404") as error:
        server.list_documents(page=2)
    assert "<" not in str(error.value)


def test_download_preserves_plain_text_and_status(respond):
    client = respond(404, text="Original file unavailable.")
    with pytest.raises(APIError, match="Original file unavailable") as error:
        client.download("/api/files/bad/")
    assert error.value.status_code == 404
