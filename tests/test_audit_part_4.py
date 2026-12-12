"""Audit part 4 (user manual list, trainings, Grid Explorer, forum): the code
fix (list_trainings follows the API's pages) and the description facts that a
caller relies on."""
import httpx

from qcdatabase_mcp import server
from qcdatabase_mcp.client import QCClient


class _Store:
    def get_active_project(self):
        return None

    def clear_token(self):
        pass


def _doc(name: str) -> str:
    return " ".join((getattr(server, name).__doc__ or "").split())


def test_list_trainings_follows_every_page(monkeypatch):
    seen = []

    def handler(request: httpx.Request):
        seen.append(request)
        page = request.url.params.get("page", "1")
        if page == "1":
            return httpx.Response(200, json={
                "count": 3, "next": "https://qc.test/api/trainings/?owned_by_me=true&page=2", "previous": None,
                "results": [{"id": "t1", "title": "Alpha"}, {"id": "t2", "title": "Bravo"}]})
        return httpx.Response(200, json={"count": 3, "next": None, "previous": "x",
                                         "results": [{"id": "t3", "title": "Charlie"}]})

    http = httpx.Client(base_url="https://qc.test", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(server, "client", lambda: QCClient(store=_Store(), access_token="tok", http=http))
    out = server.list_trainings(owned_by_me=True)
    assert len(seen) == 2
    assert all(r.url.path == "/api/trainings/" for r in seen)
    assert seen[1].url.params.get("page") == "2"
    assert seen[1].url.params.get("owned_by_me") == "true"
    assert "Alpha" in out and "Charlie" in out
    assert "(3 found)" in out


def test_training_descriptions_state_limits_and_parameters():
    assert "user_type_id" in _doc("invite_users")
    assert "invite_role" in _doc("assign_training")
    assert "at most 200" in _doc("get_training_leaderboard")
    assert "at most 200" in _doc("list_crew_sessions")
    assert "project_id" in _doc("list_crews")
    assert "trainings:write" in _doc("validate_training_bundle")
    assert "build price" in _doc("submit_training_review")


def test_grid_descriptions_name_current_kinds_and_scopes():
    catalog = _doc("get_grid_view_catalog")
    assert "pcf_files" in catalog and "drawing_versions" in catalog
    validate = _doc("validate_grid_view")
    assert "gridviews:read" in validate and "not gridviews:write" in validate
    assert "griddata:read" in _doc("get_grid_view_sources")
    assert "owner" in _doc("update_grid_view")


def test_forum_descriptions_state_paging_and_side_effects():
    assert "page_size is 1-100" in _doc("list_forum_posts")
    assert "notification" in _doc("create_forum_post")
    assert "notification" in _doc("reply_to_forum_post")
    assert "forum:write" in _doc("create_forum_post")
