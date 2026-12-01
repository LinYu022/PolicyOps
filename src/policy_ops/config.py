from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Rates(BaseModel):
    """CNY per million tokens."""

    model_config = ConfigDict(frozen=True)
    hit: Decimal = Field(ge=0)
    miss: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)

    def cost(self, hit: int, miss: int, output: int) -> Decimal:
        return (hit * self.hit + miss * self.miss + output * self.output) / 1_000_000


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)
    model: Literal["deepseek-flash"] = "deepseek-flash"
    max_output_tokens: int = Field(default=1024, gt=0)
    max_steps: int = Field(default=8, ge=0)
    request_timeout_s: float = Field(default=60.0, gt=0)
    max_cost_cny: Decimal = Field(default=Decimal("0.50"), ge=0)
    peak: Rates = Rates(hit="0.04", miss="2", output="8")
    off_peak: Rates = Rates(hit="0.02", miss="1", output="4")
    holidays: frozenset[date] = frozenset()

    def rates_at(self, timestamp: int) -> Rates:
        local = datetime.fromtimestamp(timestamp, timezone(timedelta(hours=8)))
        peak_hours = 9 <= local.hour < 12 or 14 <= local.hour < 18
        if local.weekday() < 5 and local.date() not in self.holidays and peak_hours:
            return self.peak
        return self.off_peak
