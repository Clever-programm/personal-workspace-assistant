from core.agent.mcp_client import expose_name, parse_sse_urls


def test_parse_sse_urls_skips_blanks() -> None:
    assert parse_sse_urls(" http://a/sse, ,http://b/sse ") == ["http://a/sse", "http://b/sse"]
    assert parse_sse_urls("") == []


def test_unique_tool_name_stays_plain() -> None:
    assert expose_name("http://mcp-gitlab:8000/sse", "list_issues", shared=False) == "list_issues"


def test_shared_name_is_qualified_by_host() -> None:
    left = expose_name("http://mcp-gitlab:8000/sse", "list_issues", shared=True)
    right = expose_name("http://mcp-university:8000/sse", "list_issues", shared=True)
    assert left != right
    assert "list_issues" in left
    assert "gitlab" in left
