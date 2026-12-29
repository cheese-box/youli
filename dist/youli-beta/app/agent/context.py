"""面向模型的近期记录。完整的审批和工具回执仍留在业务库。"""

import json

HISTORY_CHARS = 24000


def recent_history(messages, run_id):
    """从新到旧选取完整记录，只保留本次任务最近一次观察的正文。"""
    remaining = HISTORY_CHARS - 2
    history = []
    has_page = False
    for message in messages:
        data = message.data
        if message.kind == "approval":
            proposal = data["proposal"]
            data = {"kind": data["kind"], "summary": proposal.get("summary", proposal.get("text"))}
        elif message.kind == "tool_result":
            tool = data["tool"]
            result = data["result"]
            if tool == "search_knowledge" and not message.key.startswith(run_id + ":"):
                continue
            if tool == "update_case":
                result = {k: v for k, v in result.items() if k != "facts"}
            if tool == "observe_browser":
                if has_page or not message.key.startswith(run_id + ":"):
                    result = {"ok": result.get("ok"), "summary": "较早的观察，已省略页面正文"}
                else:
                    has_page = True
                    if result.get("platform") and result.get("evidence"):
                        # 本地证据路径、订单链接和完整编号无需发送给模型。
                        result = {**result, "evidence": {"id": result["evidence"]["id"]}}
            data = {"tool": tool, "result": result}
        entry = {
            "role": message.role,
            "kind": message.kind,
            "content": message.content,
            "data": data,
        }
        size = len(json.dumps(entry, ensure_ascii=False)) + 2
        if size > remaining:
            break
        history.append(entry)
        remaining -= size
    return history[::-1]
