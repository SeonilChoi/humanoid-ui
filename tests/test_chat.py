"""Chat loop over the Anthropic API with a scripted LLM and a fake gateway: approval gates, declines, errors."""

import asyncio
import json
from types import SimpleNamespace as NS

import anthropic
import httpx
import pytest

from humanoid_ui.chat_anthropic import AnthropicChat
from humanoid_ui.config import ChatSettings


class FakeStream:
    def __init__(self, message):
        self.message = message

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        async def gen():
            for b in self.message.content:
                if b.type == "text":
                    yield NS(type="text", text=b.text)
        return gen()

    async def get_final_message(self):
        return self.message


class FakeClient:
    """Plays back one response per request and records the requests."""

    def __init__(self, responses):
        self.responses, self.requests = list(responses), []
        self.beta = NS(messages=NS(stream=self._stream))

    def _stream(self, **req):
        self.requests.append({**req, "messages": list(req["messages"])})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return FakeStream(r)


class FakePort:
    def __init__(self):
        self.calls = []

    async def tools(self):
        return [{"name": n, "description": n, "input_schema": {"type": "object"}}
                for n in ("walk", "stop", "wait_for_task")]

    async def call(self, name, args):
        self.calls.append((name, args))
        return json.dumps({"status": "started", "task_id": "t1"})


def text(t):
    return NS(type="text", text=t)


def use(i, name, inp):
    return NS(type="tool_use", id=i, name=name, input=inp)


def msg(content, stop):
    return NS(content=content, stop_reason=stop)


def make(responses, **kw):
    s = ChatSettings(provider="anthropic", approval_timeout=kw.pop("approval_timeout", 5.0), **kw)
    port, client = FakePort(), FakeClient(responses)
    return AnthropicChat(s, port, client, asyncio.Lock()), port, client


async def run(chat, text_in, answer=None):
    events = []

    async def emit(e):
        events.append(e)
        if e["type"] == "tool_call" and e["needs_approval"] and answer is not None:
            asyncio.get_running_loop().call_soon(chat.answer, e["id"], answer)

    await chat.send(text_in, emit)
    return events


async def test_approved_moving_tool_reaches_the_gateway():
    chat, port, client = make([msg([text("ok"), use("u1", "walk", {"vx": 0.2, "duration": 2})], "tool_use"),
                               msg([text("walking")], "end_turn")])
    ev = await run(chat, "walk forward", answer=True)
    assert port.calls == [("walk", {"vx": 0.2, "duration": 2})]
    assert [e["type"] for e in ev] == ["assistant_delta", "tool_call", "tool_result", "assistant_delta", "turn_end"]
    sent = client.requests[1]["messages"][-1]["content"][0]
    assert sent["tool_use_id"] == "u1" and "is_error" not in sent
    assert client.requests[0]["fallbacks"] == "default" and client.requests[0]["output_config"] == {"effort": "medium"}


async def test_declined_moving_tool_sends_nothing():
    chat, port, client = make([msg([use("u1", "walk", {"vx": 0.2, "duration": 2})], "tool_use"),
                               msg([text("not walking")], "end_turn")])
    ev = await run(chat, "walk", answer=False)
    assert port.calls == []
    res = [e for e in ev if e["type"] == "tool_result"][0]
    assert res["is_error"] and "declined" in res["result"]
    assert client.requests[1]["messages"][-1]["content"][0]["is_error"] is True


async def test_unanswered_approval_times_out_as_declined():
    chat, port, _ = make([msg([use("u1", "walk", {"vx": 0.2, "duration": 2})], "tool_use"),
                          msg([text("timed out")], "end_turn")], approval_timeout=0.05)
    await run(chat, "walk")
    assert port.calls == []


async def test_stop_needs_no_approval():
    chat, port, _ = make([msg([use("u1", "stop", {})], "tool_use"), msg([text("stopped")], "end_turn")])
    ev = await run(chat, "stop")
    assert port.calls == [("stop", {})]
    assert [e for e in ev if e["type"] == "tool_call"][0]["needs_approval"] is False


async def test_no_approval_when_turned_off():
    chat, port, _ = make([msg([use("u1", "walk", {"vx": 0.1, "duration": 1})], "tool_use"),
                          msg([text("ok")], "end_turn")], confirm_moving_tools=False)
    await run(chat, "walk")
    assert port.calls == [("walk", {"vx": 0.1, "duration": 1})]


async def test_refusal_runs_no_tool():
    chat, port, _ = make([msg([use("u1", "walk", {"vx": 0.2})], "refusal")])
    ev = await run(chat, "x", answer=True)
    assert port.calls == [] and ev[-1] == {"type": "turn_end", "stop_reason": "refusal"}


async def test_auth_error_drops_the_turn_and_explains():
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    err = anthropic.AuthenticationError("no key", response=httpx.Response(401, request=req), body=None)
    chat, _, _ = make([err])
    ev = await run(chat, "hello")
    assert ev == [{"type": "error", "message": AnthropicChat.CREDENTIALS_HINT}]
    assert chat.messages == []


async def test_history_keeps_full_assistant_content():
    blocks = [NS(type="thinking", thinking="", signature="s"), text("hi")]
    chat, _, client = make([msg(blocks, "end_turn"), msg([text("again")], "end_turn")])
    await run(chat, "one")
    await run(chat, "two")
    assert client.requests[1]["messages"][1] == {"role": "assistant", "content": blocks}


@pytest.mark.parametrize("bad", [None, "vx=1", [1]])
async def test_non_object_tool_input_is_not_sent(bad):
    chat, port, _ = make([msg([use("u1", "stop", bad)], "tool_use"), msg([text("ok")], "end_turn")])
    await run(chat, "x")
    assert port.calls == []


async def test_missing_credentials_type_error_is_explained():
    err = TypeError("Could not resolve authentication method. Expected one of api_key, auth_token, or credentials")
    chat, _, _ = make([err])
    assert await run(chat, "hello") == [{"type": "error", "message": AnthropicChat.CREDENTIALS_HINT}]
    assert chat.messages == []


async def test_unexpected_error_still_ends_the_turn():
    chat, _, _ = make([ValueError("boom")])
    assert await run(chat, "hello") == [{"type": "error", "message": "ValueError: boom"}]
