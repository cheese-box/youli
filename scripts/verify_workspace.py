"""离线前端验收，使用临时案件库和测试模型。"""

import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from app.main import create_app
from scripts.verify_m1_browser import ROOT, expect, find_browser, sync_playwright
from simulation.protocol_runtime import InjectedBrowserRuntime
from tests.test_m1 import SETTINGS, FakeBrowser, ScriptedModel, decision, plan


def run():
    folder = ROOT / "data" / "workspace-check"
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        model = ScriptedModel(
            [
                decision("update_case", facts={"goal": "退货退款"}),
                decision("search_knowledge", query="手机质量问题退款"),
                plan(),
                decision("observe_browser"),
                decision("send_message", text="请核实商品故障，提供退货退款方案。"),
            ]
        )
        app = create_app(
            Path(tmp),
            agent_settings=SETTINGS,
            agent_model=model,
            agent_runtime=InjectedBrowserRuntime,
            agent_browser=FakeBrowser(),
        )
        host = "http://127.0.0.1:8775"
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8775, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            b = pw.chromium.launch(executable_path=find_browser(), headless=True)
            p = b.new_page()
            errors = []
            p.on("pageerror", lambda e: errors.append(str(e)))
            p.on("response", lambda r: errors.append(r.url) if r.status >= 400 else None)
            p.set_default_timeout(4500)
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.1)
            assert server.started

            def shot(key):
                p.wait_for_timeout(200)
                for width, height in [(1440, 900), (1024, 768), (390, 844), (360, 740)]:
                    p.set_viewport_size(dict(width=width, height=height))
                    p.evaluate("""() => new Promise(done =>
                        requestAnimationFrame(() => requestAnimationFrame(() => done(true))))""")
                    if key in ("approval", "message"):
                        assert p.evaluate("""() => {
                            const feed = document.querySelector("#feed").getBoundingClientRect();
                            const card = document.querySelector(".pending").getBoundingClientRect();
                            const actions = document.querySelector(".pending .actions")
                                .getBoundingClientRect();
                            return card.top >= feed.top - 1 && (card.height + 24 > feed.height ||
                                actions.bottom <= feed.bottom + 1);
                        }"""), (key, width)
                    p.screenshot(path=folder / f"{key}-{width}.png")
                    assert p.evaluate("document.documentElement.scrollWidth<=innerWidth"), key
                    assert p.evaluate(
                        "[...document.querySelectorAll('main:not([hidden]),#stage,#stream,#feed')].every(n=>n.scrollWidth<=n.clientWidth+1)"
                    ), (key, width)
                p.set_viewport_size(dict(width=1440, height=900))
                assert not errors, errors

            p.goto(host, wait_until="networkidle")
            shot("home")
            p.locator("#hide-nav").click()
            expect(p.locator("#quick")).to_be_visible()
            p.locator("#quick [data-search]").click()
            expect(p.locator("#query")).to_be_focused()
            p.locator("#quick-new").click()
            expect(p.locator("#input")).to_be_focused()
            p.locator("#toggle").click()
            p.set_viewport_size(dict(width=390, height=844))
            p.locator("#toggle").click()
            expect(p.locator("#hide-nav")).to_be_focused()
            p.keyboard.press("Escape")
            expect(p.locator("#toggle")).to_be_focused()
            p.locator("#toggle").click()
            p.locator('[data-open="preferences"]').click()
            expect(p.locator("#preferences")).to_be_visible()
            p.locator("#reload-config").click()
            expect(p.locator("#config-status")).to_contain_text("配置已读取")
            p.keyboard.press("Escape")
            p.locator("#template").click()
            expect(p.locator("#input")).not_to_have_value("")
            p.locator("#input").fill("")
            p.set_viewport_size(dict(width=1440, height=900))
            p.locator("#examples").click()
            p.locator(".example").first.click()
            p.locator("#send").click()
            expect(p.locator(".pending")).to_be_visible()
            shot("approval")
            p.locator('nav [href="#home"]').click()
            expect(p.locator("#overview .state")).to_have_text("等待你授权")
            shot("pending")
            p.locator("#overview .case-row").first.click()
            expect(p.locator(".pending")).to_be_visible()
            p.get_by_text("批准本轮方案", exact=True).click()
            expect(p.get_by_text("确认发送", exact=True)).to_be_enabled()
            shot("message")
            p.get_by_text("拒绝并调整", exact=True).click()
            expect(p.locator(".pending")).to_have_count(0)
            for name in ["file", "sources", "log"]:
                p.locator('[data-tab="' + name + '"]').click()
                shot(name)
            for name in ["home", "cases", "laws", "library"]:
                p.locator('nav [href="#' + name + '"]').click()
                if name != "home":
                    expect(
                        p.locator("#records-list").locator("a.case-row,details").first
                    ).to_be_visible()
                shot("recent" if name == "home" else name)
                if name in ["laws", "library"]:
                    p.locator("#query").fill("消費不存在XYZ")
                    expect(p.locator(".empty")).to_be_visible()
                    p.locator("#query").fill(
                        "消费者权益保护法第24条" if name == "laws" else "CN058"
                    )
                    expect(p.locator(".entry")).to_have_count(1)
                    p.locator("summary").first.click()
                    shot(name + "-read")
                    p.locator("#clear").click()
                    if name == "library":
                        p.get_by_label("记录性质").select_option(label="单方投诉")
                        expect(p.locator(".entry")).to_have_count(15)
                        p.locator("#query").fill("CN058")
                        expect(p.locator(".entry")).to_have_count(1)
                        p.locator("#clear").click()
                        p.locator(".more").click()
                        expect(p.locator(".entry")).to_have_count(80)
                    else:
                        p.locator("#query").fill("消保法第24条")
                        expect(p.locator(".entry")).to_have_count(1)
            for name in ["cases", "debug", "demo/merchant"]:
                p.goto(host + "/" + name)
                shot(name.replace("/", "-") + "-standalone")
                if name == "cases":
                    p.locator("#q").fill("CN058")
                    expect(p.locator("details")).to_have_count(1)
                    p.locator("#clear").click()
                    expect(p.locator("details")).to_have_count(72)
            p.goto(host + "/debug")
            p.locator("#case-form button").click()
            p.locator("#obstacle").select_option("none")
            p.locator("#create-plan").click()
            p.get_by_text("批准本轮方案", exact=True).click()
            expect(p.locator("#round-status")).to_have_text("待评估")
            p.locator("#note").fill("本地流程演练已完成")
            p.get_by_text("已达目标，完成案件", exact=True).click()
            expect(p.locator("#round-status")).to_have_text("已完成")
            assert not errors, errors
            shot("debug-used")
            print(folder)
        finally:
            server.should_exit = True
            thread.join(timeout=10)


if __name__ == "__main__":
    run()
