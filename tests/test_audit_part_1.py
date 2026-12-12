"""Audit part 1 (tools ``login`` .. ``move_drawing_to_package``).

Covers the one behaviour fix of the audit and pins the description facts that
were wrong before it, each checked against the API source:

* ``upload_document`` reported "Uploaded" when the API had skipped the file.
  The upload endpoint answers 201 with an empty ``documents`` list for a file
  it rejects (wrong type, over 100 MB), so that answer is now a tool error.
* Package types are not a fixed list of six, a bearer login sees one tenant,
  archived projects are not listed, job and line spec writes need a Project
  Admin, and ``set_document_extracted_data`` replaces the stored object.

Pure unit tests: the network client is faked.
"""

from __future__ import annotations

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from qcdatabase_mcp import server


def _tools():
    return {t.name: t for t in server.mcp._tool_manager.list_tools()}


def _desc(name: str) -> str:
    return " ".join(_tools()[name].description.split())


class _Store:
    def get_active_project(self):
        return {"id": "proj-1", "name": "Test Project"}


@pytest.fixture
def local_mode(monkeypatch):
    monkeypatch.setattr(server.hosted, "hosted_enabled", lambda: False)


def _fake_upload(monkeypatch, reply):
    class Fake:
        store = _Store()

        def upload(self, path, files=None, data=None):
            return reply

    monkeypatch.setattr(server, "client", lambda: Fake())


# ---------------------------------------------------------------------------
# upload_document: a skipped file is an error, not "Uploaded"
# ---------------------------------------------------------------------------
def test_upload_document_reports_a_file_the_api_skipped(monkeypatch, tmp_path, local_mode):
    src = tmp_path / "model.dwg"
    src.write_bytes(b"AC1032 not an allowed document type")
    _fake_upload(monkeypatch, {"success": True, "documents": []})

    with pytest.raises(ToolError) as err:
        _tools()["upload_document"].fn(str(src))

    text = str(err.value)
    assert "NOT uploaded" in text and "model.dwg" in text
    assert "100 MB" in text and "PDF" in text


def test_upload_document_still_reports_a_stored_file(monkeypatch, tmp_path, local_mode):
    src = tmp_path / "cert.pdf"
    src.write_bytes(b"%PDF-1.7 certificate")
    _fake_upload(monkeypatch, {"success": True, "documents": [{"id": "doc-9", "file_name": "cert.pdf"}]})

    out = _tools()["upload_document"].fn(str(src))

    assert out.startswith("Uploaded 'cert.pdf'.") and "doc-9" in out


def test_upload_document_keeps_an_answer_without_a_documents_list(monkeypatch, tmp_path, local_mode):
    # Only an explicit empty list means "skipped"; another shape is passed on.
    src = tmp_path / "cert.pdf"
    src.write_bytes(b"%PDF-1.7 certificate")
    _fake_upload(monkeypatch, {"success": True})

    assert _tools()["upload_document"].fn(str(src)).startswith("Uploaded 'cert.pdf'.")


# ---------------------------------------------------------------------------
# Descriptions
# ---------------------------------------------------------------------------
def test_upload_descriptions_state_the_file_rules():
    for name in ("upload_document", "upload_document_version"):
        text = _desc(name)
        assert "100 MB" in text, name
        assert "WebP" in text and "XLSX" in text, name
    text = _desc("upload_document")
    assert "left unfiled" in text
    assert "separate document" in text


def test_package_type_points_to_the_package_type_list():
    # The codes are no longer spelled out: the organization's list is read
    # with 'list_package_types', and the API refuses a code that is not on it.
    for name in ("list_packages", "create_package", "update_package"):
        assert "list_package_types" in _desc(name), name
    for name in ("create_package", "update_package"):
        assert "unknown or inactive code is refused" in _desc(name), name
    assert "is_active" not in _desc("list_package_types")  # plain words, not field names
    assert "built-in" in _desc("list_package_types")


def test_session_tools_say_what_a_pinned_login_sees():
    assert "only that one" in _desc("list_tenants")
    assert "Archived projects are not listed" in _desc("list_projects")
    assert "name, code and client name" in _desc("list_projects")
    assert "give its project_id" in _desc("set_project")
    assert "hosted server" in _desc("login") and "hosted server" in _desc("logout")


def test_admin_only_writes_say_so():
    for name in ("update_project", "create_job", "update_job", "create_line_spec",
                 "update_line_spec", "attach_line_spec_documents",
                 "detach_line_spec_documents", "generate_line_spec_requirements"):
        assert "project admin rights" in _desc(name), name
    assert "Usually needs" not in _desc("update_project")


def test_line_spec_descriptions_match_the_tools():
    assert "NOT included" in _desc("list_line_specs")
    for name in ("attach_line_spec_documents", "detach_line_spec_documents"):
        assert "at most 200" in _desc(name), name
    assert "AI usage" in _desc("generate_line_spec_requirements")


def test_set_document_extracted_data_says_it_replaces():
    text = _desc("set_document_extracted_data")
    assert "REPLACES the whole stored object" in text
    assert "auto-populated" in text
    assert server._SIGNOFF_2FA_SENTENCE in text


def test_drawing_descriptions_name_values_and_side_effects():
    text = _desc("list_drawings")
    for value in ("isometric", "pid", "uploaded", "mapped", "approved"):
        assert value in text, value
    text = _desc("update_drawing")
    assert "revision_number" in text and "clears that human-audit sign-off" in text
    assert server._SIGNOFF_2FA_SENTENCE in text
    assert "refused" in _desc("move_drawing_to_package")


def test_list_item_descriptions():
    assert "default active" in _desc("create_list_item")
    assert "notification" in _desc("create_list_item")
    assert "cannot be removed" in _desc("update_list_item")
    assert "restores it" in _desc("delete_list_item")


# Tools added inside the audited range after the audit (audit follow-up PR).
_ADDED_SINCE_AUDIT = {"get_list_item_history", "get_job", "get_package", "list_package_types",
                      "get_line_spec", "update_document", "get_drawing_history"}


def test_the_range_is_the_49_tools_audited():
    names = list(_tools())
    span = names[names.index("login"):names.index("move_drawing_to_package") + 1]
    assert _ADDED_SINCE_AUDIT <= set(span)
    assert len([n for n in span if n not in _ADDED_SINCE_AUDIT]) == 49


def test_upload_tools_explain_file_path_on_both_servers():
    for name in ("upload_document", "upload_document_version"):
        text = _desc(name)
        assert "file_path" in text and "begin_upload" in text, name
