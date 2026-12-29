from typing import Literal

from pydantic import Field, ValidationError, field_validator

from app.agent.semantics import DisputeType, ObjectType
from app.schemas import InputModel

FACT_KEYS = {"description", "goal", "order_number", "purchase_date", "amount", "seller"}
FactName = Literal["description", "goal", "order_number", "purchase_date", "amount", "seller"]


class UpdateCase(InputModel):
    facts: dict[FactName, str] = Field(
        description="仅记录已知案件字段；订单号、日期、金额和商家需保留用户提供的原文。"
    )

    def checked(self):
        if not self.facts or not set(self.facts) <= FACT_KEYS:
            raise ValueError(
                "案件字段只支持 description、goal、order_number、purchase_date、amount、seller"
            )
        if any(not value or len(value) > 10000 for value in self.facts.values()):
            raise ValueError("案件字段内容为空或过长")
        return self


class SearchKnowledge(InputModel):
    query: str = Field(
        min_length=1, max_length=1000, description="消费对象、问题及诉求，勿含身份和订单号"
    )
    object_types: list[ObjectType] = Field(default_factory=list, max_length=12)
    dispute_types: list[DisputeType] = Field(default_factory=list, max_length=12)


class ProposePlan(InputModel):
    summary: str = Field(min_length=1, max_length=2000)
    goal: str = Field(min_length=1, max_length=1000)
    target_url: str = Field(min_length=1, max_length=2000)
    shared_facts: list[FactName] = Field(default_factory=list, max_length=6)
    capture_evidence: bool = Field(default=False, strict=True)
    order_hint: str = Field(default="", max_length=80, description="用户原话中的商品名或订单号")
    open_contact: bool = Field(default=False, strict=True, description="是否申请打开客服入口")
    allow_messages: bool = Field(
        default=False, strict=True, description="申请进入可核实的客服会话并沟通，首次发送需确认"
    )
    message_limit: int = Field(default=3, ge=1, le=5)
    ttl_seconds: int = Field(default=3600, ge=60, le=7200)


class ObserveBrowser(InputModel):
    pass


class BrowserAction(InputModel):
    operation: Literal[
        "click",
        "fill",
        "scroll_down",
        "scroll_up",
        "new_tab",
        "switch_tab",
        "search",
        "hover",
        "wait",
        "read_next",
        "read_previous",
    ]
    snapshot: str = Field(pattern=r"^[a-f0-9]{16}$")
    ref: str = Field(default="", pattern=r"^(e[0-9]{1,7}|t[1-3])?$")
    text: str = Field(default="", max_length=80)

    def checked(self):
        prefix = {"click": "e", "fill": "e", "switch_tab": "t", "search": "e", "hover": "e"}.get(
            self.operation
        )
        if (prefix and not self.ref.startswith(prefix)) or (not prefix and self.ref):
            raise ValueError("控件编号不匹配")
        if bool(self.text) != (self.operation in {"fill", "search"}):
            raise ValueError("只有搜索框可填写关键词")


class SendMessage(InputModel):
    text: str = Field(min_length=1, max_length=4000)


class AskUser(InputModel):
    question: str = Field(min_length=1, max_length=4000)


class Finish(InputModel):
    summary: str = Field(min_length=1, max_length=6000)


TOOLS = {
    "update_case": UpdateCase,
    "search_knowledge": SearchKnowledge,
    "propose_plan": ProposePlan,
    "observe_browser": ObserveBrowser,
    "browser_action": BrowserAction,
    "send_message": SendMessage,
    "ask_user": AskUser,
    "finish": Finish,
}


class Decision(InputModel):
    action: Literal[
        "update_case",
        "search_knowledge",
        "propose_plan",
        "observe_browser",
        "browser_action",
        "send_message",
        "ask_user",
        "finish",
    ]
    arguments: dict
    notice: str = Field(default="", max_length=300)

    def checked(self):
        parsed = TOOLS[self.action].model_validate(self.arguments)
        if isinstance(parsed, (UpdateCase, BrowserAction)):
            parsed.checked()
        if isinstance(parsed, ProposePlan) and not set(parsed.shared_facts) <= FACT_KEYS:
            raise ValueError("共享字段包含未支持的案件信息")
        self.arguments = parsed.model_dump()
        return self


class UserMessage(InputModel):
    message: str = Field(min_length=1, max_length=10000)


class ModelConfigInput(InputModel):
    model_name: str = Field(min_length=1, max_length=200)
    base_url: str = Field(min_length=1, max_length=500)
    api_key: str = Field(default="", max_length=2000)

    @field_validator("base_url")
    @classmethod
    def valid_base_url(cls, value):
        from urllib.parse import urlsplit

        parsed = urlsplit(value.rstrip("/"))
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Base URL 必须是完整的 HTTP(S) 地址，不能包含账号或密码")
        return value.rstrip("/")


class ApprovalInput(InputModel):
    request_id: str = Field(min_length=1, max_length=100)
    approved: bool = Field(strict=True)


def parse_decision(value):
    try:
        return Decision.model_validate(value).checked()
    except (ValidationError, ValueError, KeyError) as error:
        raise ValueError("模型输出不符合工具协议，未执行任何动作") from error
