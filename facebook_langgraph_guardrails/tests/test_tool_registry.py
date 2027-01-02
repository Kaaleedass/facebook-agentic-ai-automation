import pytest
from services.tool_registry import authorize_tool

def test_viewer_can_search_post_history():
    spec = authorize_tool("get_post_history", "viewer")
    assert spec.name == "get_post_history"

def test_viewer_cannot_read_admin_audit_events():
    with pytest.raises(PermissionError):
        authorize_tool("get_audit_events", "viewer")

def test_unregistered_tool_is_denied():
    with pytest.raises(PermissionError, match="not registered"):
        authorize_tool("delete_everything", "admin")

def test_mutating_publish_tool_is_admin_only():
    spec = authorize_tool("save_published_post", "admin")
    assert spec.mutating is True
    with pytest.raises(PermissionError):
        authorize_tool("save_published_post", "operator")
