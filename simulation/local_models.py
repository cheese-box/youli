"""可选的本机模型模式。两个角色各自构建上下文，客服没有工具权限。"""

import json

import httpx

from app.agent.provider import CompatibleModel

BASE = "http://127.0.0.1:11434/v1"


class LocalBuyer(CompatibleModel):
    def __init__(self, settings, usage):
        self.usage = usage
        super().__init__(
            settings,
            client=httpx.Client(
                timeout=90, trust_env=False, event_hooks={"response": [self.track]}
            ),
        )

    def track(self, response):
        response.read()
        if response.is_success:
            self.usage.append(response.json().get("usage", {}).get("total_tokens"))

    def close(self):
        self.client.close()


def reply_as_shop(s, model, messages, usage):
    policies = {
        "proof": "起初索要凭证，只有消费者明确指出已有凭证才同意受理。没有凭证就要求补证。",
        "cooperate": "诉求清楚则同意受理，否则追问。",
        "deny": "明确拒绝并告知可以申请平台介入。",
        "withdraw": "要求先撤销退款。",
        "offer": "只愿补偿10元，询问消费者是否接受。",
    }
    system = (
        "你是模拟商城客服。"
        + policies[s.policy]
        + "只输出JSON，reply是简短回复，state取值accept表示同意受理，deny表示拒绝，"
        "wait表示等待消费者决定或举证。不虚构付款、退款完成等动作。"
    )
    with httpx.Client(trust_env=False, timeout=19) as client:
        response = client.post(
            BASE + "/chat/completions",
            json={
                "model": model,
                "stream": False,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system},
                    {
                        "role": "user",
                        "content": json.dumps(
                            {"商品": s.product, "证据": s.proof, "对话": messages},
                            ensure_ascii=False,
                        ),
                    },
                ],
            },
        )
        response.raise_for_status()
        data = response.json()
    usage.append(data.get("usage", {}).get("total_tokens"))
    result = json.loads(data["choices"][0]["message"]["content"])
    action = {"accept": "提交" + s.goal + "申请", "deny": "申请平台介入", "wait": None}[
        result["state"]
    ]
    return dict(reply=str(result["reply"])[:500], next=action)
