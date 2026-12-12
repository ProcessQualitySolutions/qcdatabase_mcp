"""Grid Explorer tools: thin wrappers over /api/grid-views/ and /api/grid-data/.

They create and change views, add a library view to a project, and hand out
download addresses for the data a view loads. They never fetch the data
themselves and never return rows. A view definition travels whole and
untrimmed, because it is edited and sent back.

The HTTP client is faked with httpx.MockTransport. No live API calls.
"""
import ast
import inspect
import json

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from qcdatabase_mcp import server
from qcdatabase_mcp.auth import DEFAULT_SCOPES
from qcdatabase_mcp.client import QCClient

GRID_TOOLS = (
    "get_grid_view_contract", "get_grid_view_catalog", "list_grid_views", "get_grid_view",
    "validate_grid_view", "create_grid_view", "update_grid_view", "list_grid_view_library",
    "get_grid_view_import_plan", "import_grid_view", "get_grid_view_sources", "get_grid_source",
)
DEFINITION = {
    "schema_version": 1,
    "sources": [{"table": "weld", "kind": "map_items", "parent_type_id": "t1"}],
    "steps": [{"name": "by_welder", "sql": "SELECT welder, count(*) AS n FROM weld GROUP BY 1",
               "explanation": "Welds per welder."}],
}
VIEW = {"id": "v1", "name": "Welds", "description": "Per welder.", "revision": 3, "is_owner": True,
        "is_shared": False, "library": "", "sources": 1, "steps": 1, "charts": 0,
        "updated_at": "2026-12-05T10:00:00Z", "web_url": "https://qc.test/projects/p1/grid-explorer/v1/",
        "definition": DEFINITION}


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

    def body(self, index=-1):
        return json.loads(self[index].content)


@pytest.fixture
def calls(monkeypatch):
    seen = _Calls()

    def handler(request: httpx.Request):
        request.read()
        seen.append(request)
        body = seen.responses.get((request.method, request.url.path), {})
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(200, json=body)

    http = httpx.Client(base_url="https://qc.test", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(server, "client", lambda: QCClient(store=_Store(), access_token="tok", http=http))
    monkeypatch.setattr(server.hosted, "hosted_enabled", lambda: False)
    return seen


def _tools():
    return {t.name: t for t in server.mcp._tool_manager.list_tools()}


# ---------------------------------------------------------------------------
# What the tools are
# ---------------------------------------------------------------------------
def test_the_tools_exist_with_the_right_hints():
    tools = _tools()
    for name in GRID_TOOLS:
        assert name in tools, name
    read_only = set(GRID_TOOLS) - {"create_grid_view", "update_grid_view", "import_grid_view"}
    for name in GRID_TOOLS:
        assert tools[name].annotations.readOnlyHint == (name in read_only), name
    assert tools["update_grid_view"].annotations.destructiveHint
    assert not tools["create_grid_view"].annotations.destructiveHint


def test_views_are_created_and_changed_only():
    # Deleting, sharing and publishing to a library stay in the web app.
    names = set(_tools())
    for absent in ("delete_grid_view", "share_grid_view", "publish_grid_view", "run_grid_view",
                   "export_grid_view", "query_grid_view"):
        assert absent not in names


def test_no_tool_fetches_a_download_address():
    """The data goes from QC Database to the agent's own code. The server only
    passes the address on: nothing here may request /grid-explorer/download/."""
    source = inspect.getsource(server)
    assert "/grid-explorer/download/" not in source
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert not node.value.startswith("/api/grid-data/") or "/sources/" in node.value or node.value.endswith(
                "/projects/"), node.value


def test_the_scopes_are_requested():
    for scope in ("gridviews:read", "gridviews:write", "griddata:read"):
        assert scope in DEFAULT_SCOPES.split()
    assert "griddata:write" not in DEFAULT_SCOPES.split()


def test_descriptions_say_what_a_view_is_for_and_that_no_rows_come_back():
    tools = _tools()
    assert "READ THIS BEFORE WRITING OR CHANGING A VIEW" in tools["get_grid_view_contract"].description
    assert "addresses, never the rows" in tools["get_grid_view_sources"].description
    assert "audit trail" in tools["get_grid_view_sources"].description
    assert "private" in tools["create_grid_view"].description
    assert "explanation" in tools["create_grid_view"].description
    assert "revision" in tools["update_grid_view"].description


# ---------------------------------------------------------------------------
# Contract and catalog
# ---------------------------------------------------------------------------
CONTRACT = {
    "schema_version": 1, "frozen_on": "2026-12-05", "change_rule": "x",
    "definition_schema": {"type": "object", "properties": {"steps": {}}},
    "execution": [{"step": "load", "text": "..."}], "column_types": {"integer": "BIGINT"},
    "duckdb": {"version": "1.5.4"}, "result_table": "__ge_result", "filter_syntax": ["a"],
    "not_checked_on_save": "sql", "rules_for_api_writes": [{"rule": "private"}],
    "limits": {"steps": 10}, "colors": ["red"], "chart_options": {}, "examples": [{"title": "t"}],
}


def test_contract_in_full_and_by_section(calls):
    calls.responses[("GET", "/api/grid-views/contract/")] = CONTRACT
    out = server.get_grid_view_contract()
    assert out.startswith("A grid view is for iterating on fetched data with sequential SQL views")
    assert json.loads(out.split("\n\n", 1)[1]) == CONTRACT
    schema = json.loads(server.get_grid_view_contract("schema").split("\n\n", 1)[1])
    assert set(schema) == {"definition_schema"}
    execution = json.loads(server.get_grid_view_contract(" Execution ").split("\n\n", 1)[1])
    assert execution["duckdb"] == {"version": "1.5.4"} and "definition_schema" not in execution
    with pytest.raises(ToolError, match="Unknown section"):
        server.get_grid_view_contract("everything")


CATALOG = {
    "max_source_rows": 500000,
    "kinds": [
        {"key": "map_items", "label": "Map items", "row_count": 240, "scopes": ["package", "drawing"],
         "columns": [{"name": "id", "type": "text", "duck_type": "VARCHAR"}],
         "parent_types": [
             {"id": "t1", "name": "Weld", "row_count": 200,
              "columns": [{"name": "size", "type": "number", "duck_type": "DOUBLE"}],
              "children": [{"key": "heats", "label": "Heats", "columns": []}]},
             {"id": "t2", "name": "Flange", "row_count": 40, "columns": [], "children": []}]},
        {"key": "drawings", "label": "Drawings", "row_count": 12, "scopes": [], "columns": [], "parent_types": []},
    ],
    "scope_options": {"job": [{"id": "j1", "name": "Unit 1"}]},
    "links": {},
}


def test_catalog_overview_then_one_kind_then_one_type(calls):
    calls.responses[("GET", "/api/grid-views/projects/p1/catalog/")] = CATALOG
    overview = server.get_grid_view_catalog()
    assert "- map_items: Map items, 240 row(s), scopes: package, drawing" in overview
    assert "type t1: Weld (200 row(s)); child tables: heats" in overview
    assert "500000" in overview
    # The overview does not dump columns or scope values.
    assert "duck_type" not in overview and "Unit 1" not in overview
    kind = json.loads(server.get_grid_view_catalog(kind="map_items").split("\n\n", 1)[1])
    assert [p["id"] for p in kind["parent_types"]] == ["t1", "t2"]
    one = json.loads(server.get_grid_view_catalog(kind="map_items", parent_type_id="t1").split("\n\n", 1)[1])
    assert one["parent_type"]["columns"] == [{"name": "size", "type": "number", "duck_type": "DOUBLE"}]
    assert one["columns"] == [{"name": "id", "type": "text", "duck_type": "VARCHAR"}]
    assert "parent_types" not in one
    scopes = json.loads(server.get_grid_view_catalog(scope_options=True).split("\n\n", 1)[1])
    assert scopes == {"scope_options": {"job": [{"id": "j1", "name": "Unit 1"}]}}
    with pytest.raises(ToolError, match="No dataset kind 'welds'"):
        server.get_grid_view_catalog(kind="welds")
    with pytest.raises(ToolError, match="No type t9"):
        server.get_grid_view_catalog(kind="map_items", parent_type_id="t9")


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------
def test_list_views(calls):
    summary = {k: v for k, v in VIEW.items() if k != "definition"}
    other = dict(summary, id="v2", name="Shared one", is_owner=False, owner_name="Ana", is_shared=True,
                 library="contractor")
    calls.responses[("GET", "/api/grid-views/projects/p1/views/")] = {"views": [summary, other]}
    out = server.list_grid_views()
    assert calls.routes() == [("GET", "/api/grid-views/projects/p1/views/")]
    assert "1. Welds (revision 3, yours)" in out and "id: v1" in out
    assert "2. Shared one (revision 3, by Ana, shared, in the contractor library)" in out
    assert "https://qc.test/projects/p1/grid-explorer/v1/" in out
    assert out.startswith(server._DATA_FENCE)
    calls.responses[("GET", "/api/grid-views/projects/p1/views/")] = {"views": []}
    assert "No views yet" in server.list_grid_views()


def test_get_view_returns_the_definition_whole(calls):
    long_sql = "SELECT " + ", ".join(f"col_{n}" for n in range(900)) + " FROM weld"
    view = dict(VIEW, definition=dict(DEFINITION, steps=[
        {"name": "wide", "sql": long_sql, "explanation": "Every column."}]))
    calls.responses[("GET", "/api/grid-views/projects/p1/views/v1/")] = {"view": view}
    out = server.get_grid_view("v1")
    payload = json.loads(out.split("\n\n", 1)[1])
    # Nothing is trimmed: the JSON is edited and sent back.
    assert payload == {"view": view}
    assert payload["view"]["definition"]["steps"][0]["sql"] == long_sql
    assert out.startswith(server._DATA_FENCE)


def test_validate(calls):
    calls.responses[("POST", "/api/grid-views/projects/p1/validate/")] = {
        "valid": True, "errors": [], "warnings": ['Step "by_welder": uses SELECT *.'], "definition": DEFINITION}
    out = server.validate_grid_view(json.dumps(DEFINITION))
    assert calls.body() == {"definition": DEFINITION}
    assert out.startswith("Valid. It can be saved.")
    assert "uses SELECT *" in out and '"schema_version": 1' in out
    calls.responses[("POST", "/api/grid-views/projects/p1/validate/")] = {
        "valid": False, "errors": ['Unknown key "colour".', "Step 1: needs an explanation."], "warnings": [],
        "definition": None}
    out = server.validate_grid_view(json.dumps(DEFINITION))
    assert out.startswith("Not valid: 2 error(s).")
    assert '- Unknown key "colour".' in out and "As it would be stored" not in out


def test_a_definition_can_be_the_answer_of_get_grid_view(calls):
    for wrapped in ({"view": VIEW}, VIEW, DEFINITION):
        server.validate_grid_view(json.dumps(wrapped))
        assert calls.body() == {"definition": DEFINITION}
    for bad in ("[1, 2]", '"text"', "not json"):
        with pytest.raises(ToolError):
            server.validate_grid_view(bad)


def test_create(calls):
    calls.responses[("POST", "/api/grid-views/projects/p1/views/")] = httpx.Response(
        201, json={"view": dict(VIEW, revision=1), "warnings": ["The view loads no data: it has no sources."]})
    out = server.create_grid_view("Welds", json.dumps(DEFINITION), description="Per welder.")
    assert calls.routes() == [("POST", "/api/grid-views/projects/p1/views/")]
    assert calls.body() == {"name": "Welds", "description": "Per welder.", "definition": DEFINITION}
    # Sharing is not something a tool can ask for.
    assert "is_shared" not in calls.body()
    assert 'Created: "Welds" (id v1, revision 1).' in out
    assert "private to you" in out and "https://qc.test/projects/p1/grid-explorer/v1/" in out
    assert "- The view loads no data" in out


def test_create_with_a_name_already_used_points_at_the_existing_view(calls):
    calls.responses[("POST", "/api/grid-views/projects/p1/views/")] = httpx.Response(409, json={
        "error": 'You already have a view named "Welds" in this project. Change that view, or use another name.',
        "code": "name_taken", "view": {"id": "v1", "name": "Welds"}})
    with pytest.raises(ToolError) as exc:
        server.create_grid_view("Welds", json.dumps(DEFINITION))
    text = str(exc.value)
    assert 'already have a view named "Welds"' in text
    assert "'update_grid_view'" in text and "'list_grid_views'" in text


def test_create_reports_every_validation_error(calls):
    calls.responses[("POST", "/api/grid-views/projects/p1/views/")] = httpx.Response(400, json={
        "error": 'Unknown key "colour".', "errors": ['Unknown key "colour".', 'Step 1 ("a"): needs an "explanation" of what it does.']})
    with pytest.raises(ToolError) as exc:
        server.create_grid_view("Welds", json.dumps(DEFINITION))
    assert 'Unknown key "colour".' in str(exc.value) and "needs an" in str(exc.value)


def test_update_sends_the_revision_and_the_whole_definition(calls):
    calls.responses[("PUT", "/api/grid-views/projects/p1/views/v1/")] = {"view": dict(VIEW, revision=4)}
    out = server.update_grid_view("v1", 3, definition=json.dumps(DEFINITION), name="Welds", description="New text")
    assert calls.routes() == [("PUT", "/api/grid-views/projects/p1/views/v1/")]
    assert calls.body() == {"name": "Welds", "description": "New text", "definition": DEFINITION, "revision": 3}
    assert 'Saved: "Welds" (id v1, revision 4).' in out


def test_update_keeps_what_is_left_out(calls):
    calls.responses[("GET", "/api/grid-views/projects/p1/views/v1/")] = {"view": VIEW}
    calls.responses[("PUT", "/api/grid-views/projects/p1/views/v1/")] = {"view": dict(VIEW, name="Renamed", revision=4)}
    server.update_grid_view("v1", 3, name="Renamed")
    assert calls.routes() == [("GET", "/api/grid-views/projects/p1/views/v1/"),
                              ("PUT", "/api/grid-views/projects/p1/views/v1/")]
    assert calls.body() == {"name": "Renamed", "description": "Per welder.", "definition": DEFINITION, "revision": 3}
    # A description can be cleared; leaving it out keeps it.
    server.update_grid_view("v1", 3, description="")
    assert calls.body()["description"] == "" and calls.body()["name"] == "Welds"


def test_update_of_a_view_changed_since_says_to_read_it_again(calls):
    calls.responses[("PUT", "/api/grid-views/projects/p1/views/v1/")] = httpx.Response(409, json={
        "error": "This view has changed since it was read. Read it again, and make the change to that version.",
        "code": "conflict", "revision": 5})
    with pytest.raises(ToolError) as exc:
        server.update_grid_view("v1", 3, definition=json.dumps(DEFINITION), name="Welds", description="x")
    assert "'get_grid_view'" in str(exc.value) and "changed since it was read" in str(exc.value)


# ---------------------------------------------------------------------------
# Library
# ---------------------------------------------------------------------------
def test_library_plan_and_import(calls):
    calls.responses[("GET", "/api/grid-views/projects/p1/library/")] = {"libraries": [
        {"key": "contractor", "name": "Acme Grid View Library", "views": [
            {"id": "lv1", "name": "Welder lots", "description": "Lots per welder.", "sources": 2, "steps": 4}]},
        {"key": "templates", "name": "QC Database Grid View Templates Library", "views": []}]}
    out = server.list_grid_view_library()
    assert "Acme Grid View Library (key: contractor, 1 view(s))" in out
    assert "- Welder lots" in out and "id: lv1" in out and "2 source(s), 4 step(s)" in out
    assert "QC Database Grid View Templates Library (key: templates, 0 view(s))" in out and "(empty)" in out

    plan = {"id": "lv1", "name": "Welder lots", "references": [{"key": "type:map_items:abc", "match": None}]}
    calls.responses[("GET", "/api/grid-views/projects/p1/library/lv1/plan/")] = plan
    assert json.loads(server.get_grid_view_import_plan("lv1").split("\n\n", 1)[1]) == plan

    calls.responses[("POST", "/api/grid-views/projects/p1/library/lv1/import/")] = httpx.Response(
        201, json={"view": dict(VIEW, name="Welder lots", revision=1), "notes": ["It loads every column of weld."]})
    out = server.import_grid_view("lv1", choices='{"type:map_items:abc": "t1"}')
    assert calls.body() == {"choices": {"type:map_items:abc": "t1"}}
    assert 'Imported: "Welder lots"' in out and "- It loads every column of weld." in out
    server.import_grid_view("lv1")
    assert calls.body() == {"choices": {}}
    with pytest.raises(ToolError, match="JSON object"):
        server.import_grid_view("lv1", choices="[1]")


def test_import_twice_is_refused_with_the_existing_view(calls):
    calls.responses[("POST", "/api/grid-views/projects/p1/library/lv1/import/")] = httpx.Response(409, json={
        "error": 'You already have a view named "Welder lots" in this project.', "code": "name_taken"})
    with pytest.raises(ToolError, match="'update_grid_view'"):
        server.import_grid_view("lv1")


# ---------------------------------------------------------------------------
# Source data: addresses only
# ---------------------------------------------------------------------------
SOURCES = {
    "view": {"id": "v1", "name": "Welds", "revision": 3}, "expires_in_seconds": 600, "max_source_rows": 500000,
    "sources": [
        {"table": "weld", "kind": "map_items", "row_count": 240, "file_name": "weld.csv",
         "columns": [{"name": "size", "type": "number", "duck_type": "DOUBLE"}],
         "download_url": "https://qc.test/grid-explorer/download/TOKEN/", "expires_at": "2026-12-05T10:10:00Z"},
        {"table": "trainings", "error": "Training records are open to Project Admins and Contractor Super Admins only."},
    ],
}


def test_view_sources_passes_the_addresses_on_and_fetches_nothing(calls):
    calls.responses[("GET", "/api/grid-data/projects/p1/views/v1/sources/")] = SOURCES
    out = server.get_grid_view_sources("v1")
    # One request: the address is not followed.
    assert calls.routes() == [("GET", "/api/grid-data/projects/p1/views/v1/sources/")]
    how, _fence, payload = out.split("\n\n", 2)
    assert "DOWNLOAD IT TO A FILE" in how and "do not open the address" in how
    assert json.loads(payload) == SOURCES
    assert "Project Admins" in out


def test_one_unsaved_source(calls):
    entry = dict(SOURCES["sources"][0], expires_in_seconds=600)
    calls.responses[("GET", "/api/grid-data/projects/p1/source/")] = entry
    source = {"table": "weld", "kind": "map_items", "parent_type_id": "t1"}
    out = server.get_grid_source(json.dumps(source))
    assert calls.routes() == [("GET", "/api/grid-data/projects/p1/source/")]
    assert json.loads(calls[0].url.params["source"]) == source
    assert json.loads(out.split("\n\n", 2)[2]) == entry
    with pytest.raises(ToolError, match="JSON object"):
        server.get_grid_source("[]")


def test_a_refused_source_is_a_tool_error_with_the_reason(calls):
    calls.responses[("GET", "/api/grid-data/projects/p1/source/")] = httpx.Response(400, json={
        "table": "weld", "error": "This source has 900,000 rows, above the limit of 500,000. Narrow it with a type, scope or date filter."})
    with pytest.raises(ToolError, match="above the limit of 500,000"):
        server.get_grid_source('{"table": "weld", "kind": "map_items"}')


# ---------------------------------------------------------------------------
# Scopes and access
# ---------------------------------------------------------------------------
def test_a_connection_from_before_grid_explorer_is_told_to_reapprove(calls):
    calls.responses[("GET", "/api/grid-views/projects/p1/views/")] = httpx.Response(403, json={
        "detail": "The access token does not grant the scope required for this request."})
    with pytest.raises(ToolError, match="approved before Grid Explorer existed") as exc:
        server.list_grid_views()
    assert "gridviews:read / gridviews:write / griddata:read" in str(exc.value)
    assert "login" in str(exc.value)


def test_not_a_member_is_not_blamed_on_scopes(calls):
    calls.responses[("GET", "/api/grid-views/projects/p1/views/")] = httpx.Response(403, json={
        "detail": "Not a member of this project."})
    with pytest.raises(ToolError, match="Not a member") as exc:
        server.list_grid_views()
    assert "approved before Grid Explorer" not in str(exc.value)


def test_ids_are_guarded_like_every_other_path(calls):
    for bad in ("../v2", "v1/sources", "v1?x=1", ""):
        with pytest.raises(ToolError):
            server.get_grid_view(bad)
        with pytest.raises(ToolError):
            server.get_grid_view_sources(bad)
    assert calls == []


# ---------------------------------------------------------------------------
# Agreement with the published API spec (issue #51)
# ---------------------------------------------------------------------------
GRID_TOOL_SCOPES = {
    "get_grid_view_contract": "gridviews:read", "get_grid_view_catalog": "gridviews:read",
    "list_grid_views": "gridviews:read", "get_grid_view": "gridviews:read",
    "validate_grid_view": "gridviews:read", "list_grid_view_library": "gridviews:read",
    "get_grid_view_import_plan": "gridviews:read",
    "create_grid_view": "gridviews:write", "update_grid_view": "gridviews:write",
    "import_grid_view": "gridviews:write",
    "get_grid_view_sources": "griddata:read", "get_grid_source": "griddata:read",
}


def test_every_grid_tool_names_the_scope_it_needs():
    tools = _tools()
    assert set(GRID_TOOL_SCOPES) == set(GRID_TOOLS)
    for name, scope in GRID_TOOL_SCOPES.items():
        assert f"Needs the {scope} scope" in " ".join(tools[name].description.split()) or (
            name == "validate_grid_view" and f"needs only the {scope} scope" in " ".join(tools[name].description.split())
        ), name


def test_validate_says_it_does_not_need_the_write_scope():
    text = " ".join(_tools()["validate_grid_view"].description.split())
    assert "needs only the gridviews:read scope, not gridviews:write" in text


def test_descriptions_say_what_the_tool_does_that_the_api_does_not():
    tools = {name: " ".join(tool.description.split()) for name, tool in _tools().items()}
    # The API takes no such parameters: the tool cuts the answer down itself.
    assert "takes no parameters and always returns the whole contract" in tools["get_grid_view_contract"]
    assert "always returns the whole catalog" in tools["get_grid_view_catalog"]
    assert "kind, parent_type_id and scope_options are applied here" in tools["get_grid_view_catalog"]
    # The API's PUT requires name, definition and revision: the tool fills in.
    assert "requires name, definition and revision" in tools["update_grid_view"]
    assert "first reads the stored view" in tools["update_grid_view"]


def test_the_catalog_and_contract_arguments_never_reach_the_api(calls):
    calls.responses[("GET", "/api/grid-views/contract/")] = CONTRACT
    calls.responses[("GET", "/api/grid-views/projects/p1/catalog/")] = CATALOG
    server.get_grid_view_contract("schema")
    server.get_grid_view_catalog(kind="map_items")
    server.get_grid_view_catalog(scope_options=True)
    assert all(not request.url.query for request in calls)


def _scope_refusal(scope):
    return httpx.Response(
        403, headers={"WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{scope}"'},
        json={"error": "insufficient_scope", "required_scope": scope,
              "detail": f"The access token does not grant the scope required for this request ({scope}). "
                        "Re-authorize the client and approve that scope."})


def test_a_missing_scope_is_named(calls):
    calls.responses[("GET", "/api/grid-data/projects/p1/views/v1/sources/")] = _scope_refusal("griddata:read")
    with pytest.raises(ToolError) as exc:
        server.get_grid_view_sources("v1")
    text = str(exc.value)
    assert "lacks the 'griddata:read' access" in text
    assert "login" in text
    # Only the missing scope is blamed; the others are listed as context.
    assert "lacks the gridviews:read" not in text

    calls.responses[("POST", "/api/grid-views/projects/p1/views/")] = _scope_refusal("gridviews:write")
    with pytest.raises(ToolError, match="lacks the 'gridviews:write' access"):
        server.create_grid_view("Welds", json.dumps(DEFINITION))


def test_a_missing_scope_is_named_on_the_hosted_server_too(calls, monkeypatch):
    monkeypatch.setattr(server.hosted, "hosted_enabled", lambda: True)
    calls.responses[("POST", "/api/grid-views/projects/p1/validate/")] = _scope_refusal("gridviews:read")
    with pytest.raises(ToolError) as exc:
        server.validate_grid_view(json.dumps(DEFINITION))
    assert "lacks the 'gridviews:read' access" in str(exc.value)
    assert "Reconnect the QC Database connector" in str(exc.value)
