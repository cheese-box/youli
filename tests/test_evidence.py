from dataclasses import replace

import pytest

from app.agent.browser import StaleView
from app.agent.evidence import order_fields
from tests.test_m1 import (
    SETTINGS,
    FakeBrowser,
    ScriptedModel,
    app_client,
    approve,
    begin,
    decision,
    plan,
)


class EvidenceBrowser(FakeBrowser):
    def observe(self, cid):
        view = super().observe(cid)
        n = self.observations
        return dict(
            view,
            page_type="订单详情" if n == 1 else "客服会话",
            text="洗衣机 ¥4500\n订单号：" + ("AB123" if n == 1 else "CD456"),
            snapshot=f"{n:016x}",
        )

    def screenshot(self, cid, snapshot):
        return b"fake image"

    def action(self, cid, args, guard):
        with guard():
            raise StaleView("页面已变化")


@pytest.mark.parametrize("enabled", [True, False])
def test_archive_and_recovery(tmp_path, enabled):
    model = ScriptedModel(
        [
            plan(capture_evidence=enabled),
            decision("observe_browser"),
            decision("browser_action", operation="click", ref="e1", snapshot="0000000000000001"),
            decision("send_message", text="请换货"),
        ]
    )
    browser = EvidenceBrowser()
    with app_client(tmp_path, model, browser) as client:
        item = approve(client, begin(client))
        assert browser.observations == 2 and not browser.sent
        assert not item["pending"]
        assert "编号不一致" in item["messages"][-1]["content"]
        assert len(item["evidence"]) == (2 if enabled else 0)
        assert "order_number" not in item["facts"]
        if enabled:
            ident = item["evidence"][0]["id"]
            url = f"/api/agent/conversations/{item['id']}/evidence/{ident}"
            assert client.get(url).content == b"fake image"
            other = begin(client)
            assert client.get(url.replace(item["id"], other["id"])).status_code == 404
            (tmp_path / "evidence" / item["id"] / (ident + ".png")).write_bytes(b"changed")
            assert client.get(url).status_code == 409
        else:
            assert not (tmp_path / "evidence").exists()


def test_scope_and_ambiguous_fields():
    with pytest.raises(ValueError):
        replace(SETTINGS, extra_urls=("https://example.com/orders",)).approved_urls()
    assert order_fields(dict(page_type="订单详情", text="订单号：AB123\n订单号：CD456")) == {}
