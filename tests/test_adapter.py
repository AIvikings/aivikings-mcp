from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from aivikings_mcp.client import BackendClient
from aivikings_mcp.config import Settings
from aivikings_mcp.server import build_mcp_server, create_app


def context(token="customer-token"):
    return SimpleNamespace(
        request_context=SimpleNamespace(
            request=SimpleNamespace(
                headers={
                    "authorization": f"Bearer {token}",
                    "x-agent-id": "agent-42",
                }
            )
        )
    )


async def test_tool_schemas_and_annotations_are_preserved():
    tools = {tool.name: tool for tool in await build_mcp_server().list_tools()}
    assert len(tools) == 45
    for tool in tools.values():
        annotations = tool.model_dump(mode="json", exclude_none=True)["annotations"]
        for hint in ("readOnlyHint", "openWorldHint", "destructiveHint"):
            assert type(annotations[hint]) is bool, (tool.name, hint)
        if annotations["readOnlyHint"]:
            assert annotations["destructiveHint"] is False, tool.name
    for name in ("check_domain_availability", "check_single_domain_availability"):
        tool = tools[name]
        assert tool.inputSchema["properties"]["depth"]["default"] == "confirm"
        assert (
            "Never tell the user a likely_available name is available"
            in tool.description
        )
        assert tool.annotations.readOnlyHint is True
        assert "ctx" not in tool.inputSchema["properties"]
    assert tools["register_domain"].annotations.readOnlyHint is False
    assert tools["create_contact"].inputSchema["properties"]["nic_passport"]["default"] is None
    assert "nic_passport" not in tools["create_contact"].inputSchema["required"]
    assert tools["get_domain_audit_log"].annotations.readOnlyHint is True
    assert tools["unlock_domain"].annotations.destructiveHint is True
    assert tools["set_vikbio_cover"].inputSchema["required"] == ["handle"]
    assert tools["set_vikbio_cover"].annotations.destructiveHint is True
    assert tools["remove_vikbio_cover"].annotations.destructiveHint is True
    assert tools["list_vikbio_pages"].annotations.destructiveHint is False
    assert tools["add_vikbio_link"].inputSchema["required"] == ["handle", "url"]
    assert tools["add_vikbio_link"].annotations.destructiveHint is False
    for name in ("update_vikbio_link", "remove_vikbio_link"):
        assert tools[name].inputSchema["required"] == ["handle", "link_id"]
        assert tools[name].annotations.destructiveHint is True
    assert tools["add_vikbio_document"].inputSchema["required"] == ["handle", "file_url"]
    assert tools["add_vikbio_document"].annotations.destructiveHint is False
    for name in ("update_vikbio_document", "replace_vikbio_document_file", "remove_vikbio_document"):
        assert "document_id" in tools[name].inputSchema["required"]
        assert tools[name].annotations.destructiveHint is True


async def test_contact_identity_is_forwarded_to_backend():
    received = []

    def backend(request):
        import json
        received.append(json.loads(request.content))
        return httpx.Response(200, json={"handle": "TEST1234-AT", "nic_passport": "N1234567"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(backend)) as client:
        mcp = build_mcp_server(api=BackendClient(Settings(_env_file=None), http_client=client))
        result = await mcp._tool_manager.get_tool("create_contact").fn(
            ctx=context(), name="Test Contact", email="test@example.net", address="Test 1",
            city="Vienna", state="Vienna", country="AT", postal_code="1010",
            phone_country_code="43", phone_number="1234567", nic_passport="N1234567",
        )
    assert received[0]["arguments"]["nic_passport"] == "N1234567"
    assert result["nic_passport"] == "N1234567"


async def test_vikbio_cover_is_forwarded_with_its_position():
    received = []

    def backend(request):
        received.append((request.url.path, request.content))
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(backend)) as client:
        mcp = build_mcp_server(api=BackendClient(Settings(_env_file=None), http_client=client))
        await mcp._tool_manager.get_tool("set_vikbio_cover").fn(
            ctx=context(), handle="maya", preset="fjord", focus_y=0
        )
        await mcp._tool_manager.get_tool("set_vikbio_cover").fn(
            ctx=context(), handle="maya", photo="fog", zoom=1.5, flip=False, keep_colors=False
        )
    path, content = received[0]
    assert path == "/v1/mcp/tools/set_vikbio_cover"
    assert b'"preset":"fjord"' in content
    assert b'"focus_y":0' in content
    for part in (b'"photo":"fog"', b'"zoom":1.5', b'"flip":false', b'"keep_colors":false'):
        assert part in received[1][1]


async def test_vikbio_link_tools_are_forwarded():
    received = {}

    def backend(request):
        received[request.url.path.rsplit("/", 1)[1]] = request.content
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(backend)) as client:
        mcp = build_mcp_server(api=BackendClient(Settings(_env_file=None), http_client=client))
        for name, arguments in (
            ("add_vikbio_link", {"url": "https://x.example", "show_on_page": True, "show_from": datetime(2027, 1, 1, tzinfo=timezone.utc)}),
            ("update_vikbio_link", {"link_id": "link-1", "highlight": False}),
            ("remove_vikbio_link", {"link_id": "link-1"}),
        ):
            await mcp._tool_manager.get_tool(name).fn(ctx=context(), handle="maya", **arguments)
    assert b'"show_on_page":true' in received["add_vikbio_link"]
    assert b'"show_from":"2027-01-01T00:00:00Z"' in received["add_vikbio_link"]
    assert b'"highlight":false' in received["update_vikbio_link"]
    assert b'"link_id":"link-1"' in received["remove_vikbio_link"]


async def test_vikbio_document_tools_are_forwarded():
    received = {}

    def backend(request):
        received[request.url.path.rsplit("/", 1)[1]] = request.content
        return httpx.Response(200, json={"ok": True})

    document = {"handle": "maya", "document_id": "doc-1"}
    async with httpx.AsyncClient(transport=httpx.MockTransport(backend)) as client:
        mcp = build_mcp_server(api=BackendClient(Settings(_env_file=None), http_client=client))
        for name, arguments in (
            ("add_vikbio_document", {"handle": "maya", "file_url": "https://x.example/a.pdf"}),
            ("update_vikbio_document", {**document, "visible": False}),
            ("replace_vikbio_document_file", {**document, "file_url": "https://x.example/b.pdf"}),
            ("remove_vikbio_document", document),
        ):
            await mcp._tool_manager.get_tool(name).fn(ctx=context(), **arguments)
    assert b'"file_url":"https://x.example/a.pdf"' in received["add_vikbio_document"]
    assert b'"visible":false' in received["update_vikbio_document"]
    assert b'"document_id":"doc-1"' in received["replace_vikbio_document_file"]
    assert b'"document_id":"doc-1"' in received["remove_vikbio_document"]


async def test_bearer_and_agent_identity_forwarded_with_datetime_arguments():
    requests = []

    def backend(request):
        requests.append(request)
        return httpx.Response(200, json={"events": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(backend)) as client:
        api = BackendClient(Settings(_env_file=None), http_client=client)
        mcp = build_mcp_server(api=api)
        tool = mcp._tool_manager.get_tool("get_domain_audit_log")
        result = await tool.fn(
            ctx=context(), from_timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc)
        )
    assert result == {"events": []}
    assert requests[0].headers["authorization"] == "Bearer customer-token"
    assert requests[0].headers["x-agent-id"] == "agent-42"
    assert requests[0].url.path == "/v1/mcp/tools/get_domain_audit_log"
    assert b"2026-01-01T00:00:00Z" in requests[0].content


@pytest.mark.parametrize("status", [302, 401, 403, 500])
async def test_errors_do_not_expose_private_backend_details(status):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                status, json={"message": "private upstream credentials"}
            )
        )
    ) as client:
        api = BackendClient(Settings(_env_file=None), http_client=client)
        with pytest.raises(ToolError) as error:
            await api.call("list_domains", context(), {})
    assert "private" not in str(error.value)
    assert str(status) in str(error.value)


async def test_discovery_challenge_and_authentication():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200 if request.headers.get("authorization") == "Bearer valid" else 401
            )
        )
    ) as backend:
        app = create_app(
            api=BackendClient(Settings(_env_file=None), http_client=backend)
        )
        async with app.app.router.lifespan_context(app.app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8081"
            ) as client:
                health = await client.get("/healthz")
                assert health.status_code == 200
                metadata = await client.get("/.well-known/oauth-protected-resource")
                assert metadata.json()["authorization_servers"] == [
                    "https://api.aivikings.ai"
                ]
                missing = await client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "list_domains"},
                    },
                )
                assert missing.status_code == 401
                assert "resource_metadata" in missing.headers["www-authenticate"]
                discovered = await client.post(
                    "/mcp",
                    headers={"Accept": "application/json, text/event-stream"},
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                )
                assert discovered.status_code == 200
                assert len(discovered.json()["result"]["tools"]) == 45
                mixed_batch = await client.post(
                    "/mcp", json=[{"method": "tools/list"}, {"method": "tools/call"}]
                )
                assert mixed_batch.status_code == 401


async def test_tokens_remain_isolated_between_requests():
    tokens = []

    def backend(request):
        tokens.append(request.headers["authorization"])
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(backend)) as client:
        api = BackendClient(Settings(_env_file=None), http_client=client)
        await api.call("get_current_user", context("alice"), {})
        await api.call("get_current_user", context("bob"), {})
    assert tokens == ["Bearer alice", "Bearer bob"]
