"""Operator web screen: robot status and text commands, served to a browser on this PC.

Not a safety function (D16): stopping the robot is the wireless or wired emergency stop and the joystick. The screen
has no control that drives the robot directly; text commands go through the LLM and the gateway's checks.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ipaddress
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import DEFAULT_CONFIG, Settings, load_settings
from .status import StatusView

STATIC = Path(__file__).resolve().parent / "static"


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class App:
    """Shared state of the running screen: one status view, one gateway, one LLM client."""

    def __init__(self, settings: Settings, start_link: bool = True, start_chat: bool = True,
                 port=None, client=None):
        self.s = settings
        g = settings.gateway
        self.view = StatusView(g.robot_kind, g.connect, settings.status.stale_after, settings.status.commander_window)
        self.start_link, self.start_chat = start_link, start_chat
        self.link = None
        self.link_error: Optional[str] = None
        self.port, self.client = port, client
        self.chat_error: Optional[str] = None
        self.gateway_note: Optional[str] = None
        self.turn_lock = asyncio.Lock()

    async def start(self) -> None:
        g = self.s.gateway
        if self.start_link and g.robot_kind == "zenoh":
            try:
                from .status import ZenohStatusSource

                self.link = ZenohStatusSource(self.view, g.connect)
            except Exception as e:  # noqa: BLE001 - shown on the screen
                self.link_error = f"status link did not open: {e}"
        if not self.s.chat.enabled:
            self.chat_error = "text commands are turned off (chat.enabled)"
        elif self.start_chat and self.port is None:
            from .chat import McpGateway

            # kept even if the first start fails: each message starts the gateway again when it is not running
            self.port = McpGateway(g)
            try:
                await self.port.start()
            except Exception as e:  # noqa: BLE001
                self.gateway_note = str(e)
        if self.port is not None and self.client is None and self.chat_error is None:
            from .chat import chat_class, make_client

            try:
                self.client = make_client(self.s.chat)
            except Exception as e:  # noqa: BLE001 - no API key, unknown provider: the status view still runs
                try:
                    self.chat_error = chat_class(self.s.chat.provider).CREDENTIALS_HINT
                except ValueError:
                    self.chat_error = str(e)

    async def stop(self) -> None:
        if self.port is not None and hasattr(self.port, "close"):
            await self.port.close()
        if self.link is not None:
            self.link.close()

    def gateway_state(self) -> dict:
        running = bool(getattr(self.port, "running", self.port is not None))
        err = getattr(self.port, "error", None) or self.gateway_note
        return {"running": running, "note": None if running else err}

    def status(self) -> dict:
        return {"type": "status", "server_t": time.time(), "gateway": self.gateway_state(), **self.view.snapshot()}

    def info(self) -> dict:
        g, c = self.s.gateway, self.s.chat
        return {
            "type": "info",
            "robot_kind": g.robot_kind,
            "connect": g.connect,
            "link_error": self.link_error,
            "chat": {"available": self.port is not None and self.chat_error is None, "error": self.chat_error,
                     "model": c.model, "confirm_moving_tools": c.confirm_moving_tools,
                     "moving_tools": c.moving_tools},
            "stale_after": self.s.status.stale_after,
        }


def create_app(settings: Settings, **kw) -> FastAPI:
    state = App(settings, **kw)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        await state.start()
        try:
            yield
        finally:
            await state.stop()

    app = FastAPI(title="humanoid-ui", lifespan=lifespan)
    app.state.ui = state
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/info")
    async def info() -> dict:
        return state.info()

    @app.get("/api/status")
    async def status() -> dict:
        return state.status()

    @app.websocket("/ws")
    async def ws(sock: WebSocket) -> None:
        await sock.accept()
        send_lock = asyncio.Lock()

        async def emit(msg: dict) -> None:
            async with send_lock:
                await sock.send_json(msg)

        chat = None
        if state.port is not None and state.chat_error is None:
            from .chat import make_chat

            chat = make_chat(settings.chat, state.port, state.client, state.turn_lock)
        turn: Optional[asyncio.Task] = None

        async def push() -> None:
            while True:
                await emit(state.status())
                await asyncio.sleep(settings.status.push_period)

        await emit(state.info())
        pusher = asyncio.create_task(push())
        try:
            while True:
                msg = await sock.receive_json()
                kind = msg.get("type")
                if kind == "chat":
                    text = str(msg.get("text", "")).strip()
                    if chat is None:
                        await emit({"type": "error", "message": state.chat_error or "text commands unavailable"})
                    elif not text:
                        await emit({"type": "error", "message": "empty message"})
                    elif turn is not None and not turn.done():
                        await emit({"type": "error", "message": "the previous message is still running"})
                    else:
                        if state.turn_lock.locked():
                            await emit({"type": "notice", "message": "waiting for another screen's command to end"})
                        turn = asyncio.create_task(chat.send(text, emit))
                elif kind == "approve" and chat is not None:
                    chat.answer(str(msg.get("id", "")), bool(msg.get("ok")))
                elif kind == "reset" and chat is not None:
                    if turn is not None and not turn.done():
                        await emit({"type": "error", "message": "wait for the running message to end"})
                    else:
                        chat.reset()
                        await emit({"type": "reset_done"})
        except WebSocketDisconnect:
            pass
        finally:
            pusher.cancel()
            if chat is not None:
                chat.decline_pending()  # nothing runs on approval from a screen that is gone

    return app


def main() -> None:
    ap = argparse.ArgumentParser(description="humanoid-ui operator screen")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    args = ap.parse_args()
    settings = load_settings(args.config)
    if not _loopback(settings.host):
        raise SystemExit(f"server.host {settings.host} is not a loopback address: the screen has no login yet "
                         "(system-architecture.md: every connection that commands the robot is authenticated)")
    import uvicorn

    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
