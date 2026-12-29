"""将有公开处理记录的案例映射至检索标签。"""

import json
from pathlib import Path

OBJECTS = {
    "汽车及出行": "汽车及相关产品类",
    "日用商品": "日用商品类",
    "电子产品": "电子产品类",
    "二手商品": "其他消费类型",
    "美妆个护与医美": "美妆个护类",
    "生活服务": "生活服务类",
    "食品餐饮": "食品饮料类",
    "教育培训": "教育培训类",
    "预付消费": "预付消费类",
    "住房相关": "其他消费类型",
    "旅游住宿": "生活服务类",
    "家用电器": "家用电器类",
    "母婴用品": "母婴用品类",
    "宠物": "其他消费类型",
    "数字服务": "数字虚拟商品类",
}
DISPUTES = {
    "商品质量": "商品质量问题",
    "虚假或夸大宣传": "虚假宣传",
    "退货退款": "退款退货争议",
    "售后履约": "售后服务纠纷",
    "食品安全": "食品安全问题",
    "预付消费": "预付消费纠纷",
    "描述不符": "虚假宣传",
    "价格与收费": "价格及收费争议",
    "计量及配送": "配送及物流纠纷",
    "电子与家电售后": "售后服务纠纷",
    "平台与网络责任": "平台责任争议",
    "个人权益": "个人权益侵害",
}


REVIEWED = {
    "CN001": "轮胎",
    "CN002": "运动鞋 微信买鞋",
    "CN003": "皮包",
    "CN004": "二手手机",
    "CN005": "汽车配件 维修配件",
    "CN006": "染发",
    "CN007": "皮鞋",
    "CN008": "大衣",
    "CN009": "珠宝换购",
    "CN010": "沙发",
    "CN011": "宾馆",
    "CN012": "电锤",
    "CN013": "羊头 肉类未熟",
    "CN014": "玉镯",
    "CN015": "手机死机",
    "CN016": "驾校",
    "CN017": "认筹",
    "CN018": "手机发烫",
    "CN019": "ktv",
    "CN020": "气瓶",
    "CN021": "砂糖",
    "CN022": "虫草 药材打粉",
    "CN023": "手机外壳",
    "CN024": "榫卯",
    "CN025": "培训退费 培训退课",
    "CN026": "保健品 保健商品",
    "CN027": "洗衣机",
    "CN028": "电动车",
    "CN029": "二手车",
    "CN030": "助听器",
    "CN031": "学习机",
    "CN032": "学习机",
    "CN033": "健康中心",
    "CN034": "转卡费 健身房转卡",
    "CN035": "化妆品",
    "CN036": "珠宝",
    "CN037": "美容卡 美容预付卡",
    "CN038": "婚介",
    "CN039": "装修贷",
    "CN040": "酒店预订 预订酒店",
    "CN041": "茶叶",
    "CN042": "乐园次卡",
    "CN043": "宠物猫",
    "CN044": "医美 无证注射 面部注射",
    "CN045": "贷款买手机 贷款购手机",
    "CN047": "过期食品 过期零食 食品过期",
    "CN048": "剧本杀 包间录像",
    "CN049": "游戏点卡",
    "CN050": "酒店退订 退订酒店",
    "CN051": "免单",
    "CN052": "二手电脑",
    "CN053": "生产日期",
    "CN054": "外卖平台",
    "CN055": "租车保险 三者险",
    "CN056": "二手包",
    "CN057": "租车押金",
}


def published_cases():
    path = Path(__file__).resolve().parents[1] / "data" / "consumer_cases.jsonl"
    for line in path.read_text(encoding="utf8").splitlines():
        r = json.loads(line)
        if (
            r["id"] not in REVIEWED
            or r["verification"] != "核对官方公开通报，未复核原始案卷"
            or r["kind"] not in {"法院判决", "调解", "监管查处"}
            or not r["outcome"]
        ):
            continue
        disputes = {
            DISPUTES[d]
            for d in r["dispute_types"]
            if d not in {"二手交易", "美妆与母婴", "教育旅游及医美服务"}
        }
        if r["id"] == "CN044":
            disputes.add("个人权益侵害")
        yield dict(
            id=r["id"],
            kind="case",
            title=r["title"],
            object_types=sorted({OBJECTS[t] for t in r["object_types"]}),
            dispute_types=sorted(disputes),
            content="。".join(
                label + r[key]
                for key, label in [
                    ("facts", ""),
                    ("claim", "消费者诉求为"),
                    ("response", "商家回应为"),
                    ("process", "处理经过为"),
                ]
                if r[key]
            ),
            source_url=r["source_url"],
            source_name=r["source_name"] + " · " + r["locator"],
            published_at=r["published_at"],
            checked_at=r["checked_at"],
            source_verified=True,
            status="published",
            synthetic=False,
            topics=[REVIEWED[r["id"]].split()],
            tags=REVIEWED[r["id"]].split(),
            related_laws=[],
            case_kind=r["kind"],
            outcome=r["outcome"],
            applicability="仅供类比。" + r["verification"] + "。",
        )
