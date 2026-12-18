"""Web server: websocket status push, chat routing, loopback-only binding."""

from pathlib import Path

from fastapi.testclient import TestClient

from humanoid_ui.config import ChatSettings, GatewaySettings, Settings, StatusSettings
from humanoid_ui.server import _loopback, create_app

from test_chat import FakeClient, FakePort, msg, text


def settings(chat_enabled=True):
    gw = GatewaySettings(dir=Path("."), config=Path("gateway.yaml"), python=Path("python"),
                         robot_kind="zenoh", connect="tcp/127.0.0.1:7447")
    return Settings(host="127.0.0.1", port=8080, gateway=gw, status=StatusSettings(push_period=0.05),
                    chat=ChatSettings(provider="anthropic", enabled=chat_enabled))


def test_websocket_sends_info_then_status_and_runs_chat():
    app = create_app(settings(), start_link=False, port=FakePort(),
                     client=FakeClient([msg([text("hello")], "end_turn")]))
    with TestClient(app) as c:
        assert c.get("/").status_code == 200
        assert c.get("/api/status").json()["link"] == "never"
        with c.websocket_connect("/ws") as ws:
            info = ws.receive_json()
            assert info["type"] == "info" and info["chat"]["available"]
            assert ws.receive_json()["type"] == "status"
            ws.send_json({"type": "chat", "text": "hi"})
            seen = []
            while not seen or seen[-1] != "turn_end":
                seen.append(ws.receive_json()["type"])
            assert "assistant_delta" in seen


def test_chat_turned_off_is_reported():
    with TestClient(create_app(settings(chat_enabled=False), start_link=False)) as c:
        info = c.get("/api/info").json()
        assert not info["chat"]["available"] and "chat.enabled" in info["chat"]["error"]


def test_only_loopback_hosts_are_allowed():
    assert _loopback("127.0.0.1") and _loopback("localhost") and _loopback("::1")
    assert not _loopback("0.0.0.0") and not _loopback("192.168.0.10")
