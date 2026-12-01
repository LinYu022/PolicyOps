from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from typing_extensions import TypedDict

from policy_ops.domain.models import Identifier, WriteDecision


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: Identifier
    request: Identifier
    as_of_date: date | None = None


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject", "edit"]
    args: dict[str, JsonValue] = Field(default_factory=dict)


class RunState(TypedDict, total=False):
    thread_id: str
    session_id: str
    request: str
    actor: dict
    as_of_date: str | None
    messages: list[dict]
    pending_write: dict
    status: str
    result: dict
    usages: list[dict]
    cost_cny: str
    steps: int
    trace: list[dict]
    raw_final_content: str | None
    retrieved_ids: list[str]
    invariants_passed: bool | None
    remaining_calls: list[dict]
    write_call_id: str
    unlocked: list[str]


def freeze_write(thread_id, name, policy_version_id, args):
    return dict(thread_id=thread_id, action_name=name, policy_version_id=policy_version_id, args=args,
                idempotency_key=WriteDecision.key_for(thread_id, name, policy_version_id, args))
