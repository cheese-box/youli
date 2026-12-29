from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ActionKind = Literal["inspect_page", "send_message"]
Obstacle = Literal["captcha", "login_expired", "human_service", "unexpected_page", "none"]


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CaseInput(InputModel):
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=10000)
    goal: str = Field(min_length=1, max_length=2000)


class PlanInput(InputModel):
    message: str = Field(default="", max_length=5000)
    obstacle: Obstacle = "captcha"


class DecisionInput(InputModel):
    approved: bool
    allowed_actions: list[ActionKind] | None = None
    ttl_seconds: int = Field(default=3600, ge=1, le=86400)

    @field_validator("allowed_actions")
    @classmethod
    def nonempty_unique_scope(cls, value):
        if value is not None and (not value or len(value) != len(set(value))):
            raise ValueError("授权范围不能为空或重复")
        return value


class ResumeInput(InputModel):
    note: str = Field(min_length=1, max_length=2000)


class StopInput(InputModel):
    note: str = Field(default="用户停止本轮，要求重新制定方案", min_length=1, max_length=2000)


class EvaluationInput(InputModel):
    outcome: Literal["reached", "unmet"]
    note: str = Field(min_length=1, max_length=2000)
