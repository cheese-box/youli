from datetime import date

from app.agent.knowledge import Knowledge


def test_archive_scope_and_search():
    knowledge = Knowledge(today=lambda: date(2026, 12, 26))
    ids = {r["id"] for r in knowledge.rows if r["id"].startswith("CN")}
    assert ids == {f"CN{i:03}" for i in range(1, 58) if i != 46}
    for query, key, kind in [
        ("洗衣机晃动多次维修质量问题", "CN027", "调解"),
        ("化妆品虚假宣传", "CN035", "监管查处"),
        ("过期食品", "CN047", "法院判决"),
    ]:
        first = knowledge.search(query)["cases"][0]
        assert (first["id"], first["case_kind"]) == (key, kind)
        assert first["source_url"].startswith("https://")
        assert "处理经过" in first["content"]
    assert not any(r["id"] in ids for r in knowledge.search("退款")["cases"])
    assert not any(
        r["id"] == "CN027"
        for r in knowledge.search("洗衣机质量问题", object_types=["食品饮料类"])["cases"]
    )
