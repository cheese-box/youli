"""离线验收。只读本地知识数据，不创建 Agent 或联系模型。"""

import json

from app.agent.knowledge import Knowledge

# 用户说法、应召回条目、首个参考案例、禁止混入的法条。
SAMPLES = [
    (
        "新手机触屏没反应，卖家只让找售后，能退钱吗",
        "consumer-law-24",
        "phone-screen",
        "consumer-law-55-1",
    ),
    ("iPhone 黑屏要求赔偿", "consumer-law-24", "phone-screen", "consumer-law-25"),
    ("笔记本电脑无法开机，谁来举证", "consumer-law-23", "phone-screen", "consumer-law-55-1"),
    ("翻新机当新手机卖", "consumer-law-55-1", "phone-renewed", "consumer-law-24"),
    ("网购皮包拆开检查就拒退", "online-3", "online-2-case", "consumer-law-55-1"),
    (
        "网店手提包没有质量问题，想七天无理由退货",
        "consumer-law-25",
        "online-2-case",
        "consumer-law-24",
    ),
    ("健身房跑路，赠送次数怎么算", "consumer-law-53", "prepaid-3-case", "consumer-law-55-1"),
    ("兴趣班换校区后离家太远，剩下的钱想要回", "prepaid-13", "prepaid-1-case", "consumer-law-25"),
    ("儿童乐园关门，年卡还能退钱吗", "prepaid-22", "prepaid-2-case", "prepaid-14"),
    ("美容院充值余额对不上，想看明细", "prepaid-25", "prepaid-4-case", "consumer-law-25"),
    ("视频会员连续包月没提醒就扣款", "reg-10", "consumer-1-case", "consumer-law-55-1"),
    ("查词软件默认勾选同意收集手机号", "reg-23", "online-5-case", "reg-10"),
    ("订房取消却被扣全款", "consumer-law-26", "consumer-2-case", "consumer-law-25"),
    ("演唱会退票规则有歧义", "consumer-law-26", "online-4-case", "consumer-law-25"),
    ("沙发半价促销被客服误导", "consumer-law-20", "online-3-case", "consumer-law-55-1"),
    (
        "理疗项目夸大效果诱导购买，怀疑欺诈",
        "consumer-law-55-1",
        "consumer-3-case",
        "consumer-law-24",
    ),
    (
        "主播保真，手串假一赔十没兑现，虚假宣传",
        "consumer-law-20",
        "online-1-case",
        "consumer-law-55-1",
    ),
]


def evaluate(knowledge):
    failures = []
    for text, law, top, blocked in SAMPLES:
        result = knowledge.search(text)
        laws = [row["id"] for row in result["laws"]]
        cases = [row["id"] for row in result["cases"]]
        if law not in laws or cases[:1] != [top] or blocked in laws:
            failures.append({"query": text, "laws": laws, "cases": cases})
    return failures


def main():
    knowledge = Knowledge()
    failures = evaluate(knowledge)
    count = len({row["id"] for row in knowledge.articles.values()})
    counts = {kind: sum(row["kind"] == kind for row in knowledge.rows) for kind in ("law", "case")}
    print(
        json.dumps(
            {
                "records": counts,
                "full_text_articles": count,
                "corpus_warning": knowledge.corpus_warning,
                "excluded_positions": knowledge.excluded,
                "passed": len(SAMPLES) - len(failures),
                "total": len(SAMPLES),
                "failures": failures,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return int(bool(failures or knowledge.excluded or knowledge.corpus_warning or not count))


if __name__ == "__main__":
    raise SystemExit(main())
