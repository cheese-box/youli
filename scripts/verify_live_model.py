"""连通性检查：仅请求一次模型决策，不执行任何浏览器工具。"""

import json

from app.agent.provider import CompatibleModel, ModelFailure
from app.agent.settings import Settings


def main():
    settings = Settings.load()
    if settings.missing:
        print("Model not configured. Set: " + ", ".join(settings.missing))
        return 2
    model = CompatibleModel(settings)
    try:
        result = model.decide(
            {
                "case": {"description": "接口测试用例：刚买的手机屏幕故障，希望退款"},
                "browser_target": settings.target_url,
                "current_plan": None,
                "history": [
                    {
                        "role": "user",
                        "kind": "text",
                        "data": {},
                        "content": "接口检查：请用 ask_user 询问购买日期，不执行浏览器操作。",
                    }
                ],
            }
        )
        print(
            json.dumps(
                {
                    "model": settings.model_name,
                    "validated_decision": result.model_dump(),
                    "browser_actions_executed": 0,
                },
                ensure_ascii=False,
            )
        )
        return 0
    except ModelFailure as error:
        print(str(error))
        return 1
    finally:
        model.close()


if __name__ == "__main__":
    raise SystemExit(main())
