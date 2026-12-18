"""Chat over the Anthropic Messages API (chat.provider: anthropic)."""

from __future__ import annotations

from typing import Any

import anthropic

from .chat import SYSTEM, Chat, Emit


class AnthropicChat(Chat):
    CREDENTIALS_HINT = "LLM API credentials are missing: run `ant auth login` or set ANTHROPIC_API_KEY, then restart."

    def _user_message(self, text: str) -> Any:
        return {"role": "user", "content": text}

    def _request(self, tools: list[dict]) -> dict:
        req: dict[str, Any] = {
            "model": self.s.model,
            "max_tokens": self.s.max_tokens,
            "system": SYSTEM,
            "tools": tools,
            "messages": self.messages,
            "output_config": {"effort": self.s.effort},
        }
        if self.s.fallbacks:
            req["betas"] = ["server-side-fallback-2026-07-01"]
            req["fallbacks"] = "default"
        return req

    def _error_message(self, e: Exception) -> str:
        if isinstance(e, anthropic.AuthenticationError):
            return self.CREDENTIALS_HINT
        if isinstance(e, anthropic.RateLimitError):
            return "LLM API rate limit reached; try again shortly."
        if isinstance(e, anthropic.APIStatusError):
            return f"LLM API error {e.status_code}: {e.message}"
        if isinstance(e, anthropic.APIConnectionError):
            return "Cannot reach the LLM API (network)."
        if isinstance(e, anthropic.AnthropicError):
            return str(e)
        # with no credentials at all the SDK raises TypeError("Could not resolve authentication method ...")
        return self.CREDENTIALS_HINT if "authentication method" in str(e) else super()._error_message(e)

    async def _turn(self, emit: Emit) -> None:
        tools = await self.port.tools()
        for _ in range(self.s.max_tool_rounds):
            async with self.client.beta.messages.stream(**self._request(tools)) as stream:
                async for event in stream:
                    if event.type == "text":
                        await emit({"type": "assistant_delta", "text": event.text})
                response = await stream.get_final_message()
            self.messages.append({"role": "assistant", "content": response.content})

            uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason == "refusal":
                await emit({"type": "turn_end", "stop_reason": "refusal"})
                return
            if not uses:
                await emit({"type": "turn_end", "stop_reason": response.stop_reason})
                return
            if response.stop_reason == "max_tokens":
                raise anthropic.AnthropicError("reply cut off at max_tokens before a tool call finished")

            results = []
            for b in uses:
                text, is_error = await self._call(b.id, b.name, b.input, emit)
                out = {"type": "tool_result", "tool_use_id": b.id, "content": text}
                if is_error:
                    out["is_error"] = True
                results.append(out)
            self.messages.append({"role": "user", "content": results})
        await emit({"type": "turn_end", "stop_reason": "max_tool_rounds"})
