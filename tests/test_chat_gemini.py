"""Chat loop over the Gemini API with a scripted model and a fake gateway."""

import asyncio
from types import SimpleNamespace as NS

import httpx
from google.genai import errors, types

from humanoid_ui.chat import make_chat
from humanoid_ui.chat_gemini import GeminiChat
from humanoid_ui.config import ChatSettings
from test_chat import FakePort, run


def chunk(*parts, finish=None):
    content = types.Content(role="model", parts=list(parts))
    return types.GenerateContentResponse(candidates=[types.Candidate(content=content, finish_reason=finish)])


def text(t):
    return types.Part.from_text(text=t)


def call(name, args, i=None):
    return types.Part(function_call=types.FunctionCall(id=i, name=name, args=args))


class FakeGemini:
    """Plays back one streamed response (a list of chunks, or an error) per request and records the requests."""

    def __init__(self, responses):
        self.responses, self.requests = list(responses), []
        self.aio = NS(models=NS(generate_content_stream=self._stream))

    async def _stream(self, model, contents, config):
        self.requests.append({"model": model, "contents": list(contents), "config": config})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r

        async def gen():
            for c in r:
                yield c
        return gen()


def make(responses, **kw):
    s = ChatSettings(approval_timeout=kw.pop("approval_timeout", 5.0), **kw)
    port, client = FakePort(), FakeGemini(responses)
    chat = make_chat(s, port, client, asyncio.Lock())
    assert isinstance(chat, GeminiChat)
    return chat, port, client


async def test_default_provider_is_gemini_and_tools_are_declared():
    chat, _, client = make([[chunk(text("hi"), finish="STOP")]])
    ev = await run(chat, "hello")
    assert ev == [{"type": "assistant_delta", "text": "hi"}, {"type": "turn_end", "stop_reason": "end_turn"}]
    cfg = client.requests[0]["config"]
    assert client.requests[0]["model"] == "gemini-3.8-flash"
    assert [d.name for d in cfg.tools[0].function_declarations] == ["walk", "stop", "wait_for_task"]
    assert cfg.automatic_function_calling.disable is True


async def test_approved_moving_tool_reaches_the_gateway_and_result_goes_back():
    chat, port, client = make([[chunk(text("ok"), call("walk", {"vx": 0.2, "duration": 2}, "c1"), finish="STOP")],
                               [chunk(text("walking"), finish="STOP")]])
    ev = await run(chat, "walk forward", answer=True)
    assert port.calls == [("walk", {"vx": 0.2, "duration": 2})]
    assert [e["type"] for e in ev] == ["assistant_delta", "tool_call", "tool_result", "assistant_delta", "turn_end"]
    sent = client.requests[1]["contents"]
    assert sent[1].role == "model" and sent[1].parts[1].function_call.name == "walk"
    assert sent[2].role == "user"   # the Gemini API rejects role "tool"
    resp = sent[2].parts[0].function_response
    assert resp.name == "walk" and "result" in resp.response


async def test_declined_moving_tool_sends_nothing():
    chat, port, client = make([[chunk(call("walk", {"vx": 0.2, "duration": 2}), finish="STOP")],
                               [chunk(text("not walking"), finish="STOP")]])
    ev = await run(chat, "walk", answer=False)
    assert port.calls == []
    assert [e for e in ev if e["type"] == "tool_result"][0]["is_error"]
    assert "declined" in client.requests[1]["contents"][2].parts[0].function_response.response["error"]


async def test_call_without_args_is_an_empty_object():
    chat, port, _ = make([[chunk(call("stop", None), finish="STOP")], [chunk(text("stopped"), finish="STOP")]])
    await run(chat, "stop")
    assert port.calls == [("stop", {})]


async def test_safety_finish_runs_no_tool():
    chat, port, _ = make([[chunk(call("walk", {"vx": 0.2}), finish="SAFETY")]])
    ev = await run(chat, "x", answer=True)
    assert port.calls == [] and ev[-1] == {"type": "turn_end", "stop_reason": "refusal"}


async def test_history_keeps_every_model_part():
    first = [chunk(types.Part(text="", thought=True, thought_signature=b"sig")), chunk(text("hi"), finish="STOP")]
    chat, _, client = make([first, [chunk(text("again"), finish="STOP")]])
    await run(chat, "one")
    await run(chat, "two")
    model_turn = client.requests[1]["contents"][1]
    assert model_turn.role == "model" and model_turn.parts[0].thought_signature == b"sig"


async def test_bad_key_drops_the_turn_and_explains():
    err = errors.ClientError(400, {"error": {"code": 400, "message": "API key not valid.", "status": "INVALID_ARGUMENT"}})
    chat, _, _ = make([err])
    assert await run(chat, "hello") == [{"type": "error", "message": GeminiChat.CREDENTIALS_HINT}]
    assert chat.messages == []


async def test_rate_limit_and_network_errors_are_explained():
    err = errors.ClientError(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}})
    chat, _, _ = make([err, httpx.ConnectError("down")])
    assert "rate limit" in (await run(chat, "a"))[0]["message"]
    assert "network" in (await run(chat, "b"))[0]["message"]


async def test_system_prompt_can_be_replaced():
    chat, _, client = make([[chunk(text("ok"), finish="STOP")]], system="scoring prompt")
    await run(chat, "hi")
    assert client.requests[0]["config"].system_instruction == "scoring prompt"


def busy(code=503):
    return errors.APIError(code, {"error": {"code": code, "message": "high demand", "status": "UNAVAILABLE"}})


async def test_a_busy_server_is_asked_again(monkeypatch):
    monkeypatch.setattr(GeminiChat, "retry_waits", (0.0, 0.0))
    chat, _, client = make([busy(), busy(), [chunk(text("hi"), finish="STOP")]])
    ev = await run(chat, "hello")
    assert ev == [{"type": "assistant_delta", "text": "hi"}, {"type": "turn_end", "stop_reason": "end_turn"}]
    assert len(client.requests) == 3


async def test_a_busy_server_gives_up_after_the_retries(monkeypatch):
    monkeypatch.setattr(GeminiChat, "retry_waits", (0.0,))
    chat, _, client = make([busy(), busy()])
    ev = await run(chat, "hello")
    assert ev[-1]["type"] == "error" and "503" in ev[-1]["message"]
    assert len(client.requests) == 2


async def test_a_silent_api_ends_the_turn_with_an_error(monkeypatch):
    monkeypatch.setattr(GeminiChat, "idle_timeout", 0.05)
    chat, _, client = make([[chunk(text("hi"), finish="STOP")]])

    async def silent(model, contents, config):
        async def gen():
            await asyncio.sleep(5)
            yield chunk(text("late"), finish="STOP")
        return gen()

    client.aio.models.generate_content_stream = silent
    ev = await run(chat, "hello")
    assert ev[-1]["type"] == "error" and "did not answer" in ev[-1]["message"]


async def test_a_daily_quota_error_says_which_limit_and_when_it_frees_up():
    msg = ("You exceeded your current quota, please check your plan and billing details.\n"
           "* Quota exceeded for metric: x/generate_content_free_tier_requests, limit: 20, model: m, "
           "description: Generate content requests per day limit exceeded on Free Tier. See https://x.\n"
           "Please retry in 2h16m48.25s.")
    chat, _, _ = make([errors.APIError(429, {"error": {"code": 429, "message": msg, "status": "RESOURCE_EXHAUSTED"}})])
    ev = await run(chat, "hello")
    m = ev[-1]["message"]
    assert ev[-1]["type"] == "error" and "per day limit" in m and "Limit: 20." in m and "retry in 2h16m" in m


async def test_a_call_with_a_wrong_argument_type_is_not_offered_for_approval(monkeypatch):
    chat, port, _ = make([[chunk(call("walk", {"vx": "fast", "duration": 2}, "c1"), finish="STOP")],
                          [chunk(text("sorry"), finish="STOP")]])

    async def tools():
        return [{"name": "walk", "description": "walk", "input_schema": {
            "type": "object", "properties": {"vx": {"type": "number"}, "duration": {"type": "number"}}}}]

    monkeypatch.setattr(port, "tools", tools)
    ev = await run(chat, "walk fast", answer=True)
    assert port.calls == []
    assert ev[0]["type"] == "tool_call" and ev[0]["needs_approval"] is False
    assert ev[1]["type"] == "tool_result" and ev[1]["is_error"] and "vx: not a number" in str(ev[1]["result"])
