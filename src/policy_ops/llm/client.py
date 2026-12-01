import json
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Iterable
from copy import deepcopy
from decimal import Decimal
from typing import Annotated, Any, Self

import httpx
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion
from pydantic import BaseModel, Field, model_validator

from policy_ops.config import Settings

Count = Annotated[int, Field(strict=True, ge=0)]
Payload = dict[str, Any]


class Usage(BaseModel):
    prompt_tokens: Count
    prompt_cache_hit_tokens: Count
    prompt_cache_miss_tokens: Count
    completion_tokens: Count

    @model_validator(mode="after")
    def check_cache_split(self) -> Self:
        if self.prompt_cache_hit_tokens + self.prompt_cache_miss_tokens != self.prompt_tokens:
            raise ValueError("cache split differs from prompt_tokens")
        return self


class BudgetExceeded(RuntimeError):
    pass


class TaskLLM(ABC):
    """One instance per task on a single async event loop."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.steps = 0
        self.usages: list[Usage] = []
        self.billing_log: list[dict] = []
        self.spent = Decimal(0)
        self.reserved = Decimal(0)
        self.stopped = False

    async def complete(self, messages: list[Payload], tools: list[Payload] | None = None) -> ChatCompletion:
        cfg = self.settings
        body = dict(model=cfg.model, messages=messages, max_tokens=cfg.max_output_tokens,
                    thinking={"type": "disabled"})
        if tools:
            body["tools"] = tools
        encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        prompt_bound = len(encoded.encode("utf-8")) + 512
        tariffs = (cfg.peak, cfg.off_peak)
        input_price = max(max(r.hit, r.miss) for r in tariffs)
        output_price = max(r.output for r in tariffs)
        hold = (prompt_bound * input_price + cfg.max_output_tokens * output_price) / 1_000_000
        if self.stopped or self.steps >= cfg.max_steps:
            raise BudgetExceeded("task stopped or step limit reached")
        if self.spent + self.reserved + hold > cfg.max_cost_cny:
            raise BudgetExceeded("insufficient task budget")
        self.steps += 1
        self.reserved += hold

        # An ambiguous transport/usage failure leaves its reservation outstanding.
        response, usage = await self._execute(body)
        rates = cfg.rates_at(response.created)
        cost = rates.cost(usage.prompt_cache_hit_tokens, usage.prompt_cache_miss_tokens,
                          usage.completion_tokens)
        self.reserved -= hold
        self.spent += cost
        self.usages.append(usage)
        self.billing_log.append({**usage.model_dump(), "created": response.created,
                                 "response_id": response.id, "model": response.model,
                                 "rates": rates.model_dump(mode="json")})
        if self.spent + self.reserved > cfg.max_cost_cny or usage.completion_tokens > cfg.max_output_tokens:
            self.stopped = True
            raise BudgetExceeded("provider usage exceeded task budget or output limit")
        return response

    @abstractmethod
    async def _execute(self, body: Payload) -> tuple[ChatCompletion, Usage]: ...


class DeepSeekClient(TaskLLM):
    def __init__(self, settings: Settings, *, api_key: str, http_client: httpx.AsyncClient | None = None):
        super().__init__(settings)
        self.sdk = AsyncOpenAI(api_key=api_key, base_url="https://api.deepseek.com",
                               max_retries=0, timeout=settings.request_timeout_s, http_client=http_client)

    async def _execute(self, body: Payload) -> tuple[ChatCompletion, Usage]:
        body = body.copy()
        thinking = body.pop("thinking")
        raw = await self.sdk.chat.completions.with_raw_response.create(
            **body, extra_body={"thinking": thinking}
        )
        usage = Usage.model_validate(raw.http_response.json()["usage"])
        return raw.parse(), usage

    async def aclose(self) -> None:
        await self.sdk.close()


class MockLLM(TaskLLM):
    def __init__(self, settings: Settings, responses: Iterable[Payload]):
        super().__init__(settings)
        self.responses = deque(responses)
        self.received: list[tuple[list[Payload], list[Payload]]] = []

    async def _execute(self, body: Payload) -> tuple[ChatCompletion, Usage]:
        self.received.append(deepcopy((body["messages"], body.get("tools", []))))
        raw = self.responses.popleft()
        return ChatCompletion.model_validate(raw), Usage.model_validate(raw["usage"])
