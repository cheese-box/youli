"""真实 Chromium + browser-use + 对话 UI 验收；模型使用明确标注的协议替身。"""

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "data" / "m1-browser-check"
ARTIFACTS.mkdir(parents=True, exist_ok=True)


def find_browser():
    cached = sorted(
        (Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright").glob(
            "chromium-*/chrome-win64/chrome.exe"
        ),
        reverse=True,
    )
    candidates = cached + [
        Path(os.environ.get("ProgramFiles", "C:/Program Files"))
        / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
        / "Microsoft/Edge/Application/msedge.exe",
    ]
    for path in candidates:
        if path.exists():
            return str(path)
    raise RuntimeError("请安装 Chrome/Edge 或在脚本中配置已有 Chromium 路径")


def wait_server():
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8766/health", timeout=1) as response:
                if response.status == 200:
                    return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError("测试服务启动超时；请查看 data/m1-browser-check 下的服务日志")


def run():
    for port in (8766, 9233):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=find_browser(),
            headless=True,
            args=["--remote-debugging-address=127.0.0.1", "--remote-debugging-port=9233"],
        )
        inspector = playwright.chromium.connect_over_cdp("http://127.0.0.1:9233")
        try:
            for scenario in ("refusal", "order", "settlement", "changed", "rewritten"):
                blocked = scenario in {"changed", "rewritten"}
                feedback = "refusal" if blocked else scenario
                folder = ARTIFACTS / (scenario + "-" + str(time.time_ns()))
                folder.mkdir()
                env = {
                    **os.environ,
                    "YOULI_DATA_DIR": str(folder),
                    "YOULI_SMOKE_SCENARIO": feedback,
                }
                log = (folder / "server.log").open("w", encoding="utf-8")
                server = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "uvicorn",
                        "tests.m1_browser_harness:app",
                        "--host",
                        "127.0.0.1",
                        "--port",
                        "8766",
                    ],
                    cwd=ROOT,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                page = None
                try:
                    wait_server()
                    page = browser.new_page(viewport={"width": 1600, "height": 1000})
                    errors = []
                    page.on(
                        "pageerror",
                        lambda error, current_errors=errors: current_errors.append(str(error)),
                    )
                    page.goto("http://127.0.0.1:8766", wait_until="networkidle")
                    page.locator("#input").fill("手机屏幕有质量问题，商家拒绝退款，我想退货退款。")
                    page.locator("#send").click()
                    plan = page.get_by_role("button", name="批准本轮方案", exact=True)
                    expect(plan).to_be_enabled(timeout=20000)
                    page.screenshot(path=str(folder / "plan.png"), full_page=True)
                    if scenario == "refusal":
                        page.locator('[data-tab="sources"]').click()
                        source = page.locator("#sources details").first
                        expect(source).to_be_visible()
                        expect(source).to_contain_text("消费者权益保护法第二十四条")
                        expect(source).to_contain_text("手机屏幕反复失灵")
                        expect(source).to_contain_text("裁判结果")
                        expect(source).to_contain_text("同类对象与纠纷")
                        expect(source.locator("a.source").first).to_have_attribute(
                            "href", re.compile(r"^https://www\.samr\.gov\.cn/")
                        )
                        source.screenshot(path=str(folder / "knowledge.png"))
                        page.locator('[data-tab="stream"]').click()
                    plan.click()
                    if feedback == "refusal":
                        confirm = page.get_by_role("button", name="确认发送", exact=True)
                        expect(confirm).to_be_enabled(timeout=40000)
                        page.screenshot(path=str(folder / "message.png"), full_page=True)
                        if blocked:
                            merchant = next(
                                tab
                                for context in inspector.contexts
                                for tab in context.pages
                                if "/demo/merchant?scenario=refusal" in tab.url
                            )
                            if scenario == "changed":
                                merchant.locator("#scenario").select_option("settlement")
                            else:
                                merchant.locator("#message").evaluate(
                                    "el => el.oninput = () => { el.value = '已改写'; }"
                                )
                        confirm.click()
                        if not blocked:
                            expect(page.locator("#feed")).to_contain_text("尚未退款", timeout=30000)
                    elif scenario == "order":
                        expect(page.locator("#feed")).to_contain_text("请补充订单号", timeout=40000)
                    else:
                        expect(page.locator("#feed")).to_contain_text("你是否接受", timeout=40000)
                    expect(page.locator("#status")).to_have_text(
                        "需要核实后继续" if blocked else "等待你补充", timeout=20000
                    )
                    page.screenshot(path=str(folder / "result.png"), full_page=True)
                    summaries = page.request.get(
                        "http://127.0.0.1:8766/api/agent/conversations"
                    ).json()
                    item = page.request.get(
                        "http://127.0.0.1:8766/api/agent/conversations/" + summaries[0]["id"]
                    ).json()
                    receipts = item["receipts"]
                    sends = [row for row in receipts if row["name"] == "send_message"]
                    if blocked:
                        assert len(sends) == 1 and sends[0]["status"] == "failed", receipts
                        reason = "页面内容已变化" if scenario == "changed" else "消息或控件发生变化"
                        assert reason in item["error"], item["error"]
                    else:
                        assert all(row["status"] == "succeeded" for row in receipts), receipts
                    sent = sum(row["status"] == "succeeded" for row in sends)
                    assert sent == (1 if scenario == "refusal" else 0)
                    assert not errors, errors
                    merchant_pages = [
                        tab
                        for context in inspector.contexts
                        for tab in context.pages
                        if "/demo/merchant" in tab.url and "scenario=" + feedback in tab.url
                    ]
                    assert merchant_pages, "browser-use did not open the real merchant page"
                    viewport = merchant_pages[-1].evaluate(
                        "() => ({width:innerWidth,height:innerHeight})"
                    )
                    assert viewport == {"width": 1600, "height": 1000}, viewport
                    expect(merchant_pages[-1].locator(".customer")).to_have_count(sent)
                    results.append(
                        {
                            "scenario": scenario,
                            "tool_calls": [r["name"] for r in receipts],
                            "sends": sent,
                            "blocked": blocked,
                            "page_errors": errors,
                            "artifacts": str(folder),
                        }
                    )
                finally:
                    for context in inspector.contexts:
                        for tab in context.pages:
                            if tab.url.startswith("http://127.0.0.1:8766/demo/merchant?"):
                                tab.close()
                    if page is not None:
                        page.close()
                    server.terminate()
                    try:
                        server.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait(timeout=5)
                    log.close()
        finally:
            browser.close()
    (ARTIFACTS / "results.json").write_text(
        json.dumps(
            {"model": "protocol fixture, not live AI", "results": results},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    run()
