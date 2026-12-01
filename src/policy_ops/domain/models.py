import hashlib
import json
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

Identifier = Annotated[str, Field(min_length=1, pattern=r"\S")]


def digest(value: JsonValue) -> str:
    canonical = json.dumps(value, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class WriteDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    thread_id: Identifier
    action_name: Identifier
    policy_version_id: Identifier
    args: dict[str, JsonValue]
    idempotency_key: Identifier

    @staticmethod
    def key_for(thread_id: str, action_name: str, policy_version_id: str,
                args: dict[str, JsonValue]) -> str:
        return digest([thread_id, action_name, policy_version_id, args])

    @model_validator(mode="after")
    def verify_key(self) -> Self:
        if self.idempotency_key != self.key_for(
            self.thread_id, self.action_name, self.policy_version_id, self.args
        ):
            raise ValueError("idempotency_key does not match decision")
        return self
