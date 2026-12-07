"""The Factory MCP server at `/mcp` (m2-plan.md, T4; D7 and D8): its bearer
token, its tools, and how a result and a refusal come back, over the Brain's
own app against the fake Omnigent and GitHub."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ai_factory.brain.app import create_app
from ai_factory.brain.dispatch import RESTARTED
from ai_factory.brain.work import TOOLS

from fakes.brain import MCP
from fakes.world import BASE, LEAN, World, acme
from fakes.world import world as make_world

ACCEPT = {"Accept": "application/json, text/event-stream"}
AUTH = {**ACCEPT, "Authorization": f"Bearer {MCP}"}


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with make_world(tmp_path, acme(LEAN)) as made:
        yield made


@pytest.fixture
def client(world: World) -> Iterator[TestClient]:
    with TestClient(create_app(world.brain, loops=False), base_url=BASE) as client:
        yield client


def rpc(
    client: TestClient,
    method: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] = AUTH,
) -> Any:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", json=body, headers=headers)


def tool(client: TestClient, name: str, **arguments: Any) -> dict[str, Any]:
    response = rpc(client, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200
    result: dict[str, Any] = response.json()["result"]
    return result


@pytest.mark.parametrize(
    "headers",
    [ACCEPT, {**ACCEPT, "Authorization": "Bearer nope"}, {**ACCEPT, "Authorization": MCP}],
)
def test_mcp_needs_the_token(client: TestClient, headers: dict[str, str]) -> None:
    response = rpc(client, "tools/list", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_mcp_without_the_token_in_the_env(world: World, client: TestClient) -> None:
    del world.brain.config.env["AIF_MCP_TOKEN"]
    assert rpc(client, "tools/list").status_code == 401


def test_mcp_lists_the_tools(client: TestClient) -> None:
    response = rpc(client, "tools/list")
    assert response.status_code == 200
    tools = response.json()["result"]["tools"]
    assert [t["name"] for t in tools] == list(TOOLS)
    for found in tools:
        assert found["description"] and "\n    " not in found["description"]
        assert "session_id" in found["inputSchema"]["required"]


def test_mcp_initializes(client: TestClient) -> None:
    params = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    }
    response = rpc(client, "initialize", params)
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["serverInfo"]["name"] == "acme factory"
    assert "tools" in result["capabilities"]
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert client.post("/mcp", json=note, headers=AUTH).status_code == 202


def test_a_tool_result(world: World, client: TestClient) -> None:
    n = world.issue("Add a greeting", "ready")
    builder = world.session("builder")
    result = tool(client, "factory_get", session_id=builder, item=f"#{n}")
    assert result["isError"] is False
    assert result["structuredContent"]["state"] == "ready"
    assert result["content"][0]["type"] == "text"
    assert '"state": "ready"' in result["content"][0]["text"]


def test_a_refusal(world: World, client: TestClient) -> None:
    result = tool(client, "factory_get", session_id="conv_nobody", item="#1")
    assert result["isError"] is True
    assert result["structuredContent"]["error"] == "not_your_role"
    assert result["structuredContent"]["message"]


def test_a_survey_and_dispatch_over_mcp(world: World, client: TestClient) -> None:
    n = world.issue("Add a greeting", "ready")
    foreman = world.session("foreman")
    found = tool(client, "factory_survey", session_id=foreman, mode="tick")["structuredContent"]
    [action] = found["actions"]
    out = tool(client, "factory_dispatch", session_id=foreman, action_id=action["action_id"])
    assert out["structuredContent"]["title"] == "acme:builder:#1"
    assert world.state(n) == ["factory:building"]


def test_mcp_checks_the_host(client: TestClient) -> None:
    response = rpc(client, "tools/list", headers={**AUTH, "Host": "evil.example:6790"})
    assert response.status_code == 400


def test_mcp_before_the_server_starts(world: World) -> None:
    client = TestClient(create_app(world.brain, loops=False), base_url=BASE)
    assert rpc(client, "tools/list").status_code == 503


def test_mcp_after_a_restart(world: World) -> None:
    app = create_app(world.brain, loops=False)
    for _ in range(2):
        with TestClient(app, base_url=BASE) as client:
            assert rpc(client, "tools/list").status_code == 200


def test_the_start_rolls_back_a_dispatch_stopped_midway(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    claim = world.brain.store.claim(
        item=n, lane="build", role="builder", from_state="ready", to_state="building"
    )
    assert claim is not None
    with TestClient(create_app(world.brain, loops=False), base_url=BASE):
        pass
    found = world.brain.store.get_claim(claim)
    assert found is not None and found["reason"] == RESTARTED
