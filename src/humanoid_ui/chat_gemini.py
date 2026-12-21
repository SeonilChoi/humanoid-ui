"""Chat over the Gemini API with the google-genai SDK (chat.provider: gemini, the default).

Function calling is manual (automatic function calling off) so that moving tools wait for the operator. The model's
turn is kept as it came, every part included, so thought signatures go back with the function calls.
"""

from __future__ import annotations

import asyncio
import itertools
from typing import Any

import httpx
from google.genai import errors, types

from .chat import Chat, Emit

REFUSALS = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY"}
TRANSIENT = {500, 502, 503, 504}   # server side and temporary (e.g. 503 "high demand"): the request is sent again


def _quota_message(msg: str) -> str:
    """What the API says about the limit (which one, for which model) and when it frees up, on one line."""
    lines = [ln.strip(" *") for ln in msg.splitlines()]
    what = next((ln.split("description:", 1)[1].strip() for ln in lines if "description:" in ln), "")
    limit = next((ln.split("limit:", 1)[1].split(",")[0].strip() for ln in lines if "limit:" in ln), "")
    retry = next((ln for ln in lines if ln.lower().startswith("please retry in")), "")
    if not (what or retry):
        return "LLM API rate limit reached; try again shortly."
    return " ".join(p for p in ("LLM API quota reached (429).", what, f"Limit: {limit}." if limit else "", retry) if p)


class GeminiChat(Chat):
    CREDENTIALS_HINT = "LLM API key is missing or invalid: set GEMINI_API_KEY (a Google AI Studio key), then restart."

    _ids = itertools.count(1)
    idle_timeout = 60.0   # s without a chunk from the API: the turn ends with an error instead of hanging
    retry_waits = (2.0, 5.0, 10.0)   # s before each new attempt; nothing was shown or run yet, so a retry is safe

    def _user_message(self, text: str) -> Any:
        return types.Content(role="user", parts=[types.Part.from_text(text=text)])

    def _config(self, tools: list[dict]) -> types.GenerateContentConfig:
        decls = [types.FunctionDeclaration(name=t["name"], description=t["description"],
                                           parameters_json_schema=t["input_schema"]) for t in tools]
        return types.GenerateContentConfig(
            system_instruction=self.system,
            max_output_tokens=self.s.max_tokens,
            tools=[types.Tool(function_declarations=decls)],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )

    def _error_message(self, e: Exception) -> str:
        if isinstance(e, errors.APIError):
            msg = e.message or str(e)
            if e.code in (401, 403) or "API key" in msg or "API_KEY" in msg:
                return self.CREDENTIALS_HINT
            if e.code == 429:
                return _quota_message(msg)
            return f"LLM API error {e.code}: {msg}"
        if isinstance(e, asyncio.TimeoutError):
            return f"The LLM API did not answer within {self.idle_timeout:g} s; send the message again."
        if isinstance(e, httpx.TransportError):
            return "Cannot reach the LLM API (network)."
        return super()._error_message(e)

    async def _turn(self, emit: Emit) -> None:
        config = self._config(await self.port.tools())
        for _ in range(self.s.max_tool_rounds):
            for attempt in itertools.count():
                parts: list[types.Part] = []
                finish = None
                try:
                    stream = await asyncio.wait_for(self.client.aio.models.generate_content_stream(
                        model=self.s.model, contents=list(self.messages), config=config), self.idle_timeout)
                    chunks = stream.__aiter__()
                    while True:
                        try:
                            chunk = await asyncio.wait_for(chunks.__anext__(), self.idle_timeout)
                        except StopAsyncIteration:
                            break
                        feedback = getattr(chunk, "prompt_feedback", None)
                        if feedback is not None and getattr(feedback, "block_reason", None):
                            finish = "SAFETY"
                        for cand in (chunk.candidates or [])[:1]:
                            for p in (cand.content.parts if cand.content and cand.content.parts else []):
                                parts.append(p)
                                if p.text and not p.thought:
                                    await emit({"type": "assistant_delta", "text": p.text})
                            if cand.finish_reason:
                                finish = getattr(cand.finish_reason, "name", str(cand.finish_reason))
                    break
                except errors.APIError as e:
                    # only before anything arrived: a half-received reply is not asked for twice
                    if e.code not in TRANSIENT or parts or attempt >= len(self.retry_waits):
                        raise
                    await asyncio.sleep(self.retry_waits[attempt])
            if parts:
                self.messages.append(types.Content(role="model", parts=parts))

            calls = [p.function_call for p in parts if p.function_call]
            if finish in REFUSALS:
                await emit({"type": "turn_end", "stop_reason": "refusal"})
                return
            if not calls:
                await emit({"type": "turn_end", "stop_reason": "end_turn" if finish in (None, "STOP") else finish.lower()})
                return
            if finish == "MAX_TOKENS":
                raise RuntimeError("reply cut off at max_tokens before a tool call finished")

            results = []
            for c in calls:
                call_id = c.id or f"call_{next(self._ids)}"
                text, is_error = await self._call(call_id, c.name, {} if c.args is None else c.args, emit)
                results.append(types.Part.from_function_response(
                    name=c.name, response={"error": text} if is_error else {"result": text}))
            self.messages.append(types.Content(role="user", parts=results))   # the Gemini API takes only user / model
        await emit({"type": "turn_end", "stop_reason": "max_tool_rounds"})
