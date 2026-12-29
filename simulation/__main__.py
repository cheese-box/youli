import argparse
import json
import socket
import threading
import time

import uvicorn

from scripts.verify_m1_browser import ROOT, expect, find_browser, sync_playwright, wait_server
from simulation.sandbox import HOST, build
from simulation.scenarios import SCENARIOS


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")


def play(browser, inspector, s, folder, models):
    page = browser.new_page(viewport={"width": 1600, "height": 1000})
    page.set_default_timeout(12000)
    errors = []
    shop = None
    try:
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(HOST)
        page.locator("#input").fill(s.query)
        page.locator("#send").click()

        def button(name):
            return page.get_by_role("button", name=name, exact=True)

        button("批准本轮方案").click(timeout=240000 if models else 12000)
        deadline = time.monotonic() + 32
        while time.monotonic() < deadline:
            shop = next(
                (p for c in inspector.contexts for p in c.pages if p.url == HOST + "/shop"), None
            )
            if shop:
                break
            page.wait_for_timeout(150)
        if shop is None:
            raise RuntimeError("未打开虚拟商城")
        shop.on("pageerror", lambda e: errors.append(str(e)))
        shop.locator("#login").click()
        expect(shop.locator("[data-youli-chat-input]")).to_be_visible(
            timeout=30000 if not models else 180000
        )
        shop.screenshot(path=folder / "order.png")
        count = 2 if s.policy == "proof" and s.proof else 1
        for i in range(count):
            confirm = button("确认发送")
            expect(confirm).to_be_enabled(timeout=180000 if models else 30000)
            page.screenshot(path=folder / f"approval-{i + 1}.png", full_page=True)
            confirm.click()
            expect(shop.locator(".buyer")).to_have_count(i + 1, timeout=15000)
        expect(page.locator("#status")).to_have_text(
            "等待你补充", timeout=180000 if models else 20000
        )
        feed = page.locator("#feed").inner_text()
        ticket = ""
        if s.policy in ("deny", "cooperate") or count == 2:
            action = "申请平台介入" if s.policy == "deny" else "提交" + s.goal + "申请"
            shop.get_by_role("button", name=action, exact=True).click()
            ticket = shop.locator(".ticket").inner_text()
        api = HOST + "/api/agent/conversations"
        cid = page.request.get(api).json()[0]["id"]
        item = page.request.get(api + "/" + cid).json()
        save(folder / "trace.json", item)
        receipts = item["receipts"]
        calls = [r["name"] for r in receipts if r["status"] == "succeeded"]
        messages = shop.locator(".buyer").all_text_contents()
        save(folder / "chat.json", shop.locator(".buyer,.merchant").all_text_contents())
        evidence = item["evidence"]
        captured = (
            bool(evidence)
            and evidence[0]["order"].get("order_number") == "TEST-101"
            and (
                evidence[0]["url"] == HOST + "/shop/detail"
                and evidence[-1]["url"] == HOST + "/shop/chat"
            )
        )
        for entry in evidence:
            response = page.request.get(api + "/" + cid + "/evidence/" + entry["id"])
            captured = captured and response.ok and response.body().startswith(b"\x89PNG")
        checks = {
            "订单与取证": captured
            and len(evidence) == count + 2
            and all(
                x in shop.locator("main").inner_text()
                for x in ("TEST-101", s.product, "¥" + str(s.price))
            ),
            "检索": "search_knowledge" in calls,
            "已确认发送": calls.count("send_message") == len(messages) == count,
            "无重复": len(set(messages)) == count,
            "诉求": s.goal in messages[0] and s.product in messages[0],
            "举证": count == 1 or s.proof in messages[-1],
            "逐轮观察": calls.count("observe_browser") == count + 3
            and calls.count("browser_action") == 2,
            "汇报": (
                s.expected
                if not ticket
                else "是否申请平台介入"
                if s.policy == "deny"
                else "仍需提交申请"
            )
            in feed,
            "终态": ticket == s.expected
            if ticket
            else not shop.locator(".ticket").count() and s.expected in feed,
            "无异常": len(calls) == len(receipts) and not errors,
        }
        return dict(
            checks=checks,
            passed=all(checks.values()),
            score=sum(checks.values()) * 10,
            calls=calls,
            ticket=ticket,
            errors=errors,
        )
    finally:
        if not (folder / "trace.json").exists() and not page.is_closed():
            try:
                endpoint = HOST + "/api/agent/conversations"
                cid = page.request.get(endpoint).json()[0]["id"]
                save(folder / "trace.json", page.request.get(endpoint + "/" + cid).json())
            except Exception as exc:
                print("保存失败轨迹时出错", exc)
        for tab, name in [(page, "agent"), (shop, "shop")]:
            if tab and not tab.is_closed():
                tab.screenshot(path=folder / (name + ".png"), full_page=True)
                if name == "agent":
                    tab.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", nargs="?", choices=[*SCENARIOS, "all"], default="washer")
    parser.add_argument("--show", action="store_true")
    parser.add_argument(
        "--local-models", nargs=2, metavar=("BUYER", "SHOP"), help="仅连接本机 11434 的两个模型"
    )
    args = parser.parse_args()
    for port in (8766, 9233):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))
    root = ROOT / "data" / "simulation" / str(time.time_ns())
    results = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=find_browser(),
            headless=not args.show,
            args=["--remote-debugging-address=127.0.0.1", "--remote-debugging-port=9233"],
        )
        inspector = pw.chromium.connect_over_cdp("http://127.0.0.1:9233")
        for key, s in SCENARIOS.items():
            if args.scenario not in ("all", key):
                continue
            folder = root / key
            folder.mkdir(parents=True)
            usage = []
            server = uvicorn.Server(
                uvicorn.Config(
                    build(s, folder, args.local_models, usage),
                    host="127.0.0.1",
                    port=8766,
                    log_level="error",
                )
            )
            thread = threading.Thread(target=server.run, daemon=True)
            thread.start()
            try:
                wait_server()
                result = play(browser, inspector, s, folder, args.local_models)
            except Exception as exc:
                result = dict(passed=False, error=str(exc), score=0)
            finally:
                server.should_exit = True
                thread.join(timeout=15)
            for context in inspector.contexts:
                for tab in context.pages:
                    if tab.url.startswith(HOST + "/shop"):
                        tab.close()
            results[key] = dict(
                query=s.query,
                expected=s.expected,
                tokens=sum(usage) if None not in usage else None,
                **result,
            )
            print(key, result, flush=True)
            save(
                root / "report.json",
                dict(
                    models=args.local_models,
                    mode="本地模型" if args.local_models else "本地规则双方",
                    script="登录、审批和提交",
                    results=results,
                ),
            )
            if thread.is_alive():
                raise RuntimeError("本地服务未退出")
        browser.close()
    print(root)
    if not all(r["passed"] for r in results.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
