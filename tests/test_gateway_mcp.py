"""The real humanoid-llm-gateway behind McpGateway (its stage-1 mock robot). Skipped without the gateway's venv."""

import json
from pathlib import Path

import pytest

from humanoid_ui.chat import McpGateway
from humanoid_ui.config import load_gateway

GW = Path(__file__).resolve().parents[2] / "humanoid-llm-gateway"
MOCK = GW / "config" / "gateway.yaml"


def mock_gateway():
    gw = load_gateway(GW, MOCK, None)
    if not gw.python.exists():
        pytest.skip("humanoid-llm-gateway venv not found")
    if gw.robot_kind != "mock":
        pytest.skip("gateway.yaml is not set to the mock robot")
    return gw


async def test_tools_and_a_walk_through_the_real_gateway():
    port = McpGateway(mock_gateway())
    await port.start()
    try:
        names = {t["name"] for t in await port.tools()}
        assert {"walk", "stop", "get_status", "wait_for_task"} <= names
        started = json.loads(await port.call("walk", {"vx": 0.1, "vy": 0, "wz": 0, "duration": 0.2}))
        assert started["status"] == "started"
        end = json.loads(await port.call("wait_for_task", {"task_id": started["task_id"], "timeout": 5}))
        assert end["result"] == "succeeded"
    finally:
        await port.close()
