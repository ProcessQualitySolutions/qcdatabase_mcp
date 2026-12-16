import json

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from qcdatabase_mcp import server


def test_public_registry_is_current_and_lossless(monkeypatch):
    monkeypatch.setattr(server, "client", lambda: pytest.fail("unexpected authenticated request"))
    calls = []

    def fetch(url, **kwargs):
        assert url == "https://qcdatabase.ai/skills/index.json"
        assert "Authorization" not in kwargs["headers"]
        assert kwargs["timeout"] > 0
        items = [{"name": f"skill-{n}", "description": "Use when " + "a" * 1100,
                  "repo_url": "https://example.test/a", "git_clone_url": "https://example.test/a.git"}
                 for n in range(51 + len(calls))]
        calls.append(json.dumps({"skills": items, "future": True}, indent=2) + "\n")
        return httpx.Response(200, text=calls[-1], request=httpx.Request("GET", url))

    monkeypatch.setattr(server.httpx, "get", fetch)
    first = server.get_skill_registry()
    second = server.get_skill_registry()
    assert [first, second] == calls
    assert first != second


@pytest.mark.parametrize("status,body", [(503, "internal"), (200, "internal"), (200, '{}'),
                                          (200, '{"skills":"internal"}'), (None, "")])
def test_registry_errors_do_not_leak_details(monkeypatch, status, body):
    def fetch(url, **kwargs):
        if status is None:
            raise httpx.ReadTimeout("internal")
        return httpx.Response(status, text=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(server.httpx, "get", fetch)
    with pytest.raises(ToolError, match="skill registry") as error:
        server.get_skill_registry()
    assert "internal" not in str(error.value)
