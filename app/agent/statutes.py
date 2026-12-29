"""按法名和条号查本地原文。只有已配置适用主题的条款参与模糊检索。"""

import hashlib
import json
import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "laws" / "laws.jsonl"
PROFILES = ROOT / "app" / "data" / "law_topics.json"
# 只为本次比对过的版本提供核对标记。换行统一后计算，原始导入文件保持不变。
REVIEWED_SHA256 = "a336c3182e11512bc2f0ba1cad3e91c4592337986e17927c20aef0e52a8859aa"
CHECKED = date(2026, 12, 26)
BOOKS = {
    "民法典": (
        "civil",
        "全国人民代表大会",
        "最高人民法院",
        "https://www.court.gov.cn/zixun/xiangqing/233181.html",
    ),
    "消费者权益保护法": (
        "consumer",
        "全国人大常委会",
        "市场监管总局",
        "https://www.samr.gov.cn/zw/zfxxgk/fdzdgknr/fgs/art/2023/art_0a323e046fba43f0b6e9e977f1e8d5fc.html",
    ),
    "电子商务法": (
        "ecom",
        "全国人大常委会",
        "工业和信息化部",
        "https://www.miit.gov.cn/zwgk/zcwj/flfg/art/2022/art_fa48eb1becd2411eabf4081c716b62f6.html",
    ),
}
ALIASES = {"消保法": "消费者权益保护法", "消法": "消费者权益保护法", "电商法": "电子商务法"}
NUM = r"[零〇一二三四五六七八九十百千0-9]+"
CITATION = re.compile(
    rf"(?:中华人民共和国)?({'|'.join(BOOKS | ALIASES)})》?第?({NUM})条(?!之[一二三四五六七八九十])"
)
NEXT = re.compile(rf"(?:、|,|，|和|及)第?({NUM})条")
ARTICLE = re.compile(rf"第({NUM})条")


def load_articles(day, path=CORPUS):
    original = path.read_text(encoding="utf-8")
    if hashlib.sha256(original.encode()).hexdigest() != REVIEWED_SHA256:
        raise ValueError("法律原文快照已改变，请重新核对来源、条号和效力日期")
    if day < CHECKED:
        return {}
    index = {}
    for line in original.splitlines():
        row = json.loads(line)
        if date.fromisoformat(row["effective_from"]) > day or (
            row["effective_to"] and date.fromisoformat(row["effective_to"]) <= day
        ):
            continue
        book = row["law_name"].removeprefix("中华人民共和国")
        code, issuer, site, url = BOOKS[book]
        match = ARTICLE.match(row["content"])
        article = match[0]
        record = {
            "kind": "law",
            "full_text": True,
            "id": f"{code}-{row['article']}",
            "title": row["law_name"] + article,
            "issuer": issuer,
            "article": article,
            "content": row["content"],
            "source_name": site,
            "source_url": url,
            "source_verified": True,
            "checked_at": CHECKED.isoformat(),
            "effective_from": row["effective_from"],
            "status": "effective",
            "applicability": "按条号查得整条原文，适用时需核实事实、款项和时间。",
        }
        if row["effective_to"]:
            record["effective_until"] = row["effective_to"]
        index[book, row["article"]] = index[book, match[1]] = record
    return index


def by_reference(text, index):
    """None 表示未指定法条。条号不存在时不回退到模糊匹配。"""
    text = re.sub(r"\s+", "", text).replace("〇", "零")
    found = {}
    requested = False
    for match in CITATION.finditer(text):
        requested = True
        book = ALIASES.get(match[1], match[1])
        number = match[2]
        end = match.end()
        while True:
            record = index.get((book, number))
            if record:
                found[record["id"]] = record
            more = NEXT.match(text, end)
            if not more:
                break
            number, end = more[1], more.end()
    return [dict(record) for record in list(found.values())[:5]] if requested else None


def topic_articles(index):
    rules = json.loads(PROFILES.read_text(encoding="utf-8"))
    if not index:
        return
    available = {row["id"] for row in index.values()}
    if rules.keys() - available:
        raise ValueError("存在无法解析的场景条号")
    for (_, number), row in index.items():
        if number.isascii() and row["id"] in rules:
            rule = rules[row["id"]]
            row["applicability"] = rule["applicability"]
            yield {**row, **rule}
