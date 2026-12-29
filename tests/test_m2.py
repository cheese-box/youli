import json
from datetime import date

import pytest

from app.agent.contracts import parse_decision
from app.agent.knowledge import Knowledge
from scripts.verify_m2 import evaluate
from tests.test_m1 import ScriptedModel, app_client, begin, decision, settle


@pytest.fixture(scope="module")
def knowledge():
    return Knowledge()


def test_local_snapshot_and_reference_integrity(knowledge):
    assert not knowledge.excluded
    laws = {row["id"] for row in knowledge.rows if row["kind"] == "law"}
    for row in knowledge.rows:
        if row["kind"] == "case":
            assert set(row["related_laws"]) <= laws
    assert evaluate(knowledge) == []


@pytest.mark.parametrize("query", ["想退款", "请问天气", "赔偿", "实体店买鞋七天无理由退货"])
def test_insufficient_or_unsupported_facts_do_not_force_match(knowledge, query):
    result = knowledge.search(query)
    assert not result["cases"]
    assert not result["laws"]


def test_prepaid_and_distance_sales_are_separate(knowledge):
    result = knowledge.search("预付卡七日无理由退款")
    assert "prepaid-14" in {row["id"] for row in result["laws"]}
    assert not any(row["id"] in {"consumer-law-25", "reg-19"} for row in result["laws"])
    result = knowledge.search("多用途预付卡七日无理由退款")
    assert not any(row["id"].startswith("prepaid-") for row in result["laws"])
    assert not result["cases"]


def test_filter_overrides_automatic_cross_category_expansion(knowledge):
    query = "冰箱不制冷，质量问题商家不肯修"
    result = knowledge.search(query)
    assert result["cases"][0]["match"] == "跨品类参考"
    filtered = knowledge.search(query, object_types=["家用电器类"])
    assert not filtered["cases"]
    assert filtered["laws"] == result["laws"]
    assert not knowledge.search("手机黑屏", dispute_types=["价格及收费争议"])["cases"]
    with pytest.raises(ValueError):
        parse_decision(
            {"action": "search_knowledge", "arguments": {"query": query, "object_types": ["不限"]}}
        )


def test_same_tags_rank_by_meaning_not_source_order(tmp_path, knowledge):
    base = next(row for row in knowledge.rows if row["id"] == "prepaid-3-case")
    rows = [
        {
            **base,
            "id": "a",
            "title": "门店关张后月卡使用期限",
            "tags": ["计时"],
            "content": "办卡后休业，按期限折算。",
        },
        {
            **base,
            "id": "b",
            "title": "门店停业后赠课处理",
            "tags": ["赠送"],
            "content": "办卡后休业，折算额外次数。",
        },
    ]
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(rows), encoding="utf8")
    index = Knowledge(path)
    assert index.search("预付年卡跑路")["cases"][0]["id"] == "a"
    assert index.search("预付送了十节又跑路")["cases"][0]["id"] == "b"


def test_time_boundary_and_invalid_sources(tmp_path, knowledge):
    law = next(r for r in knowledge.rows if r["id"] == "consumer-law-24")
    case = next(r for r in knowledge.rows if r["id"] == "phone-screen")
    records = [
        {**law, "effective_until": "2027-01-02"},
        {**law, "id": "replacement", "effective_from": "2027-01-02"},
        {**law, "id": "unknown", "effective_from": "invalid"},
        {**law, "id": "future-review", "checked_at": "2030-01-01"},
        {**law, "id": "missing", "source_url": ""},
        {**law, "id": "not-verified", "source_verified": "true"},
        {**case, "id": "demo", "synthetic": True},
        {**case, "id": "withdrawn", "status": "withdrawn"},
        {**case, "id": "draft", "published_at": "2030-01-01"},
        {**case, "id": "unverified", "source_verified": False},
        case,
    ]
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(records), encoding="utf8")
    now = [date(2027, 1, 1)]
    index = Knowledge(path, today=lambda: now[0])
    for day, expected in [(1, law["id"]), (2, "replacement")]:
        now[0] = date(2027, 1, day)
        result = index.search("手机黑屏质量问题")
        assert [r["id"] for r in result["laws"]] == [expected]
        assert [r["id"] for r in result["cases"]] == ["phone-screen"]
        assert result["cases"][0]["related_laws"] == ([expected] if day == 1 else [])


def test_tool_scope_and_previous_run_isolation(tmp_path):
    model = ScriptedModel(
        [
            decision(
                "search_knowledge",
                query="冰箱不制冷",
                object_types=["家用电器类"],
                dispute_types=["商品质量问题"],
            ),
            decision("ask_user", question="何时收货？"),
            decision("finish", summary="收到补充。"),
        ]
    )
    with app_client(tmp_path, model) as client:
        item = begin(client, "冰箱不制冷")
        result = model.contexts[1]["history"][-1]["data"]["result"]
        assert not result["cases"] and result["laws"]
        assert item["receipts"][0]["result"] == result
        response = client.post(
            f"/api/agent/conversations/{item['id']}/messages", json={"message": "昨天收货"}
        )
        assert response.status_code == 202
        detail = settle(client, item["id"])
        assert detail["receipts"][0]["result"] == result
        assert all(
            msg["data"].get("tool") != "search_knowledge" for msg in model.contexts[-1]["history"]
        )


def test_entire_corpus_is_addressable_without_fuzzy_pollution(knowledge):
    from app.agent.statutes import CORPUS

    rows = [json.loads(line) for line in CORPUS.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1412
    for raw in rows:
        query = f"《{raw['law_name']}》第{raw['article']}条"
        (hit,) = knowledge.search(query)["laws"]
        assert hit["full_text"] and hit["content"] == raw["content"]
        assert hit["effective_from"] == raw["effective_from"]
    assert all("婚姻" not in row["title"] for row in knowledge.search("手机质量问题")["laws"])
    assert len([row for row in knowledge.rows if row["kind"] == "law"]) == 94


def test_direct_chinese_references_and_unknown_number(knowledge):
    rows = knowledge.search("民法典第五百八十七条、第588条，消保法第５５条第二款")["laws"]
    assert [r["id"] for r in rows] == ["civil-587", "civil-588", "consumer-55"]
    assert "健康严重损害" in rows[-1]["content"]
    assert knowledge.search("电商法第二十一条")["laws"][0]["id"] == "ecom-21"
    assert not knowledge.search("民法典第9999条关于定金")["laws"]
    assert not knowledge.search("民法典第1260条")["cases"]


@pytest.mark.parametrize(
    ("text", "expected", "excluded"),
    [
        ("购物平台不给我开发票", {"consumer-22", "ecom-14"}, {"consumer-law-44"}),
        ("网购被默认勾选保险", {"ecom-19", "consumer-9"}, {"reg-23", "consumer-29"}),
        ("商家收了定金后违约，能双倍返还吗", {"civil-586", "civil-587"}, {"ecom-21"}),
        ("网购的快递被弄丢了", {"civil-832", "civil-833", "ecom-20"}, {"civil-587"}),
        ("购物平台一直不退押金", {"ecom-21"}, {"civil-587", "ecom-38"}),
        ("给店家交了订金", set(), {"civil-586", "civil-587"}),
        ("12315投诉多久有回复", {"consumer-46"}, {"ecom-59"}),
        ("隐私泄露，怎么删除个人信息", {"consumer-29", "civil-1037"}, {"ecom-24"}),
        ("商场摔伤要求赔偿", {"civil-1198", "consumer-49"}, {"consumer-law-55-1"}),
        ("演唱会退票条款存在歧义", {"civil-498"}, {"consumer-law-25"}),
    ],
)
def test_added_scenarios(knowledge, text, expected, excluded):
    found = {r["id"] for r in knowledge.search(text)["laws"]}
    assert expected <= found
    assert not excluded & found


def test_unreviewed_corpus_does_not_replace_original_knowledge(monkeypatch, tmp_path):
    from app.agent.statutes import load_articles

    path = tmp_path / "laws.jsonl"
    path.write_text("{}", encoding="utf8")
    monkeypatch.setattr("app.agent.knowledge.load_articles", lambda day: load_articles(day, path))
    k = Knowledge()
    assert k.corpus_warning
    assert not k.search("民法典第587条")["laws"]
    assert k.search("手机坏了要退款")["laws"][0]["id"] == "consumer-law-24"
