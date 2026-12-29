"""订单页感知与动作分离。整页文本仅在本地浏览器会话和当前模型请求中使用。"""

import base64
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.agent.browser import StaleView
from app.storage import fingerprint

SCRIPT = Path(__file__).with_suffix(".js").read_text(encoding="utf8")
OPERATIONS = (
    "search",
    "click",
    "hover",
    "scroll_up",
    "scroll_down",
    "wait",
    "read_next",
    "read_previous",
)
WINDOW = 12000


def search_allowed(hint, word):
    return bool(
        word
        and word.strip() == word
        and word in hint
        and (word == hint or len(word) >= 2 and not hint.isdecimal())
        and not re.search(r"验证码|密码|口令|https?://", word, re.I)
    )


def accessibility(page):
    """保留浏览器计算出的语义名称、层级与展开状态，不取输入框值和链接地址。"""
    cdp = page.context.new_cdp_session(page)
    try:
        nodes = cdp.send("Accessibility.getFullAXTree")["nodes"]
    finally:
        cdp.detach()
    lines = []
    for node in nodes:
        role = node.get("role", {}).get("value", "")
        if node.get("ignored") or role in {
            "StaticText",
            "InlineTextBox",
            "LineBreak",
            "none",
            "generic",
        }:
            continue
        name = node.get("name", {}).get("value", "")
        attrs = {
            p["name"]: p["value"].get("value")
            for p in node.get("properties", [])
            if p["name"] in {"selected", "expanded", "disabled", "checked", "level"}
        }
        lines.append(
            json.dumps(
                [node.get("parentId"), node["nodeId"], role, name, attrs], ensure_ascii=False
            )
        )
    return re.sub(
        r"((?:验证码|口令|动态码|密码)\s*[:：]?\s*)\S+|https?://\S+", "[已隐藏]", "\n".join(lines)
    )


@dataclass
class Surface:
    part: int = 0
    parts: int = 0
    current: dict = field(default_factory=dict)
    actions: list = field(default_factory=list)
    seen: set = field(default_factory=set)
    repeat: int = 0
    query: str = ""
    contact: bool = False
    ineffective: set = field(default_factory=set)
    feedback: str = ""

    @staticmethod
    def filter_state(data):
        return fingerprint(
            [
                data["actions"],
                [
                    (c.get("name"), c.get("expanded"), c.get("selected"), c.get("options"))
                    for c in data["controls"]
                    if any(k in c for k in ("expanded", "selected", "options"))
                ],
            ]
        )

    def filter_gesture(self, page, args, action, cfg):
        from playwright.sync_api import TimeoutError as PointerTimeout

        before = page.evaluate(SCRIPT, cfg)
        if not before or before["actions"] != self.actions:
            raise StaleView("筛选控件已变化，请重新观察。")
        signature = self.filter_state(before)
        key = (cfg["url"], signature, action["ref"], action["operation"])
        if key in self.ineffective:
            raise StaleView("此操作未改变筛选状态，请换用其他控件。")
        handle = page.evaluate_handle(
            SCRIPT, dict(cfg, action=action, before=self.actions, target=True)
        )
        try:
            node = handle.as_element()
            if not node:
                raise StaleView("筛选控件已失效。")
            if args["operation"] == "hover":
                node.hover(timeout=3000)
            elif node.evaluate("n=>n.tagName") == "SELECT":
                node.select_option(label=action["label"].removeprefix("筛选 · "), timeout=3000)
            else:
                node.click(timeout=3000)
        except PointerTimeout:
            self.ineffective.add(key)
            self.feedback = "指针无法命中筛选控件，请改用其他入口。"
            return
        finally:
            handle.dispose()
        for _ in range(6):
            page.wait_for_timeout(200)
            if page.url != cfg["url"]:
                self.feedback = "页面地址已变化，请核对筛选结果。"
                return
            after = page.evaluate(SCRIPT, cfg)
            if after and self.filter_state(after) != signature:
                self.feedback = "可见控件或选中状态已变化，请核对新选项。"
                return
        self.ineffective.add(key)
        self.feedback = "未观察到筛选状态变化。请改用点击、其他时间选项或订单搜索。"

    def observe(self, page, view, is_list, hint, *, url=None, vision=False):
        url = url or page.url
        data = page.evaluate(SCRIPT, dict(url=url, list=is_list, contact=self.contact))
        if not data:
            raise StaleView("页面已切换，重新核实。")
        signature = self.filter_state(data)
        self.actions = data.pop("actions")
        self.current = {}
        raw = data.pop("text")
        controls = data.pop("controls")
        # 不按商品关键词过滤页面，长页面和控件清单均可按段遍历。
        document = (
            raw
            + "\n可见控件（含不可操作项）\n"
            + "\n".join(
                json.dumps(item, ensure_ascii=False, separators=(",", ":")) for item in controls
            )
        )
        if hasattr(page, "context"):
            document += "\n无障碍树（父节点、节点、角色、名称、状态）\n" + accessibility(page)
        self.parts = max(1, (len(document) + WINDOW - 1) // WINDOW)
        self.part = min(self.part, self.parts - 1)
        start = self.part * WINDOW
        self.current = {
            **data,
            "section": self.part + 1,
            "sections": self.parts,
            "document": document[start : start + WINDOW],
        }
        key = fingerprint([page.url, data["top"], self.part, raw, self.actions])
        self.repeat = self.repeat + 1 if key in self.seen else 0
        self.seen.add(key)
        if vision and page.url == url:
            mask = page.locator("input,textarea,[contenteditable],iframe")
            frame = page.screenshot(type="jpeg", quality=70, mask=[mask], timeout=5000)
            if page.url != url or not page.evaluate(SCRIPT, dict(url=url, list=False)):
                raise StaleView("截图时页面已变化，已丢弃。")
            self.current["image"] = base64.b64encode(frame).decode("ascii")
        view.update(
            page_key=key,
            section=self.part + 1,
            sections=self.parts,
            scroll_top=data["top"],
            can_scroll=data["top"] < data["end"] - 2,
            repeated=self.repeat,
        )
        if not view.get("requires_human"):
            view.setdefault("elements", []).extend(
                a
                for a in self.actions
                if (a["operation"] != "search" or hint)
                and (url, signature, a["ref"], a["operation"]) not in self.ineffective
            )

    def move(self, page, args, hint, url=None):
        self.feedback = ""
        op = args["operation"]
        if op in {"read_next", "read_previous"}:
            new = self.part + (1 if op == "read_next" else -1)
            if not 0 <= new < self.parts:
                raise StaleView("没有更多内容段。")
            self.part = new
            return "读取页面第" + str(new + 1) + "段"
        self.part = 0
        if op == "wait":
            page.wait_for_timeout(1400)
            return "等待加载"
        cfg = dict(url=url or page.url, list=True, contact=self.contact)
        if op in {"scroll_up", "scroll_down"}:
            if not page.evaluate(SCRIPT, dict(cfg, scroll=1 if op == "scroll_down" else -1)):
                raise StaleView("页面发生变化，未滚动。")
            label = "向下滚动" if op == "scroll_down" else "向上滚动"
        else:
            action = next(
                (a for a in self.actions if a["ref"] == args["ref"] and a["operation"] == op), None
            )
            if not action or (op == "search" and not search_allowed(hint, args["text"])):
                raise StaleView("控件或搜索范围不符，未操作。")
            if op == "hover" or (op == "click" and action["label"].startswith("筛选 · ")):
                self.filter_gesture(page, args, action, cfg)
                return action["label"]
            result = page.evaluate(
                SCRIPT, dict(cfg, action=action, text=args["text"], before=self.actions)
            )
            if not result:
                raise StaleView("控件已变化，未操作。")
            if op == "hover":
                page.mouse.move(result["x"], result["y"])
            if op == "search":
                self.query = args["text"]
            label = action["label"]
        page.wait_for_timeout(550)
        return label
