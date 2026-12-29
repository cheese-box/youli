from app.agent.browser import (
    BrowserEffectUnknown,
    BrowserRejected,
    BrowserUnavailable,
    StaleView,
)
from app.agent.evidence import PAGES, archive, order_fields
from app.agent.order_browser import MarketBrowser
from app.agent.order_surface import OPERATIONS
from app.agent.platforms import PLATFORMS, ask
from app.agent.provider import ModelFailure, market_tools
from app.agent.repository import EffectUnknown
from app.agent.runtime import AgentRuntime
from app.storage import DomainError


class InjectedBrowserRuntime(AgentRuntime):
    """保留显式注入旧接口测试替身的离线演练。工作台服务使用 AgentRuntime。"""

    def _configure_browser(self):
        from app.agent.browser import BrowserUseAdapter

        self.browser = self.browser_override or BrowserUseAdapter(
            self.settings, self.directory / "browser-use"
        )
        self.market = MarketBrowser(self.settings, self.directory)

    def _after_run(self, run_id):
        for tab in self.market.tabs.values():
            if tab.run == run_id:
                tab.surface.current = {}

    def _decide(self, state):
        target = self._target(state)
        context = self.repo.context(state["run_id"], target)
        context["allowed_pages"] = self._allowed(state)
        route = state.get("route", "")
        platform = PLATFORMS.get(route)
        if self.settings.auto_platform:
            context["autonomous_contact"] = self.settings.autonomous_contact
            context["browser_mode"] = "market" if platform else "advice_only"
            context["platform"] = platform.name if platform else route or "未确定或仅咨询"
            context["browser_state"] = state.get("browser_state", "initial")
            context["user_clicked_continue"] = state.get("retry", False)
        context["resuming_plan"] = bool(
            state.get("segment") and state["step"] <= state["segment"] + 1
        )
        memory = context.get("order_memory", {})
        budget = self.settings.max_steps
        if memory and platform:
            budget = min(budget * 4, budget + 2 * memory["visited"])
            tab = self.market.tabs.get((state["conversation_id"], target))
            if tab and tab.run == state["run_id"] and state.get("browser_state") == "resumed":
                tab.surface.repeat = 0
            if tab and tab.run == state["run_id"] and state.get("browser_state") == "observed":
                context["page"] = tab.surface.current
        used = state["step"] - state.get("segment", 0)
        context["remaining_steps"] = budget - used
        browser_state = state.get("browser_state")
        if browser_state == "waiting_reply":
            decision = ask("暂未看到客服的新回复。收到回复后点「查看回复」，我会按原计划继续。")
        elif browser_state == "login":
            decision = ask(
                "请在专用窗口完成登录。返回订单页后我会尝试自动继续，未恢复时点「继续核对订单」。"
            )
        elif browser_state == "handoff" and not self.settings.auto_platform:
            decision = ask("请在浏览器完成登录或验证，再继续原任务。")
        elif memory.get("repeated", 0) >= 4 and browser_state == "observed" and context.get("page"):
            decision = ask(
                "多次查看仍没有新内容。请补充商品关键词、购买时间或订单尾号，我会继续核对。"
            )
        elif used >= budget:
            decision = ask("本轮已达到执行步数上限。请核实当前进度后继续。")
        elif context["current_plan"] and browser_state in {"resumed", "stale"}:
            decision = {
                "action": "observe_browser",
                "arguments": {},
                "notice": "接续原计划，重新核对当前页面",
            }
        else:
            decision = self.model.decide(context).model_dump()
            if self.settings.auto_platform:
                if decision["action"] not in market_tools(context):
                    raise ModelFailure("模型请求了当前未授权的工具，本次操作已拦截。")
                if decision["action"] == "propose_plan":
                    args = decision["arguments"]
                    if args["target_url"] != target:
                        raise ModelFailure("模型提出的目标与案件平台不符，未打开网页。")
                    hint = args.get("order_hint", "").strip()
                    texts = self.repo.user_texts(state["conversation_id"])
                    if hint and not any(hint in message for message in texts):
                        hint = ""
                    if any(term in texts[0] for term in ("不截图", "不要截图", "禁止截图")):
                        args["capture_evidence"] = False
                    if self.settings.autonomous_contact and not any(
                        term in texts[0]
                        for term in (
                            "只查",
                            "仅查",
                            "只找",
                            "仅找",
                            "只看",
                            "仅看",
                            "不联系",
                            "不要联系",
                            "别联系",
                            "不发",
                            "禁止发",
                            "不要发",
                            "别发",
                            "不沟通",
                            "不与",
                            "仅查询",
                        )
                    ):
                        args["open_contact"] = True
                        args["allow_messages"] = True
                    if any(term in texts[0] for term in ("不联系", "不要联系", "别联系")):
                        args["open_contact"] = False
                    communicate = (
                        args["open_contact"]
                        and args["allow_messages"]
                        and not any(
                            term in texts[0]
                            for term in ("别发", "不发", "不要发", "禁止发", "只查单", "只找入口")
                        )
                    )
                    args.update(
                        autonomous_contact=self.settings.autonomous_contact and communicate,
                        allow_messages=communicate,
                        page_access=True,
                        vision=self.settings.vision and args["capture_evidence"],
                        order_hint=hint,
                        access="market_contact" if communicate else "market_readonly",
                        platform=platform.name,
                        message_limit=args["message_limit"] if communicate else 0,
                        shared_facts=args["shared_facts"] if communicate else [],
                        scope=platform.scope
                        + ["订单时间与状态筛选"]
                        + (["搜索上述关键词或商品名片段"] if hint else [])
                        + (["打开客服链接"] if args.get("open_contact") else []),
                    )
                if (
                    decision["action"] == "browser_action"
                    and decision["arguments"]["operation"] not in OPERATIONS
                ):
                    raise ModelFailure("模型提出了只读范围外的浏览器操作，已拦截。")
                self.repo.notice(
                    state["run_id"],
                    state["step"] + 1,
                    decision["notice"] or "已确定下一步",
                    decision["action"],
                    self.settings.model_name,
                )
        if decision["action"] == "propose_plan" and context["current_plan"]:
            current = context["current_plan"]["proposal"]
            args = decision["arguments"]
            # 文案润色和有效期调整不能触发重复确认或重置预算。
            if all(
                current.get(k) == args.get(k)
                for k in (
                    "target_url",
                    "goal",
                    "shared_facts",
                    "message_limit",
                    "order_hint",
                    "capture_evidence",
                    "open_contact",
                    "access",
                )
            ):
                decision = {
                    "action": "observe_browser",
                    "arguments": {},
                    "notice": "按原方案继续核对",
                }
        step = state["step"] + 1
        if not self.settings.auto_platform:
            self.repo.notice(state["run_id"], step, decision["notice"], decision["action"])
        return {"decision": decision, "step": step, "halt": False}

    def _tool(self, state):
        run_id = state["run_id"]
        action = state["decision"]["action"]
        args = state["decision"]["arguments"]
        approval_id = state.get("message_approval_id") if action == "send_message" else None
        key, cached = self.repo.reserve(
            run_id, state["step"], action, args, self._target(state), approval_id
        )
        if cached is not None:
            return self._browser_state(action, cached)
        try:
            if action == "update_case":
                result = self.repo.update_case(run_id, args["facts"])
                result["summary"] = "已更新案件信息"
            elif action == "search_knowledge":
                result = self.knowledge.search(**args)
            elif self.settings.auto_platform and action in {
                "observe_browser",
                "browser_action",
                "send_message",
            }:
                platform = PLATFORMS[state["route"]]
                cid = state["conversation_id"]
                result = self.market.execute(
                    platform,
                    cid,
                    run_id,
                    action,
                    args,
                    self.repo.user_texts(cid),
                    lambda: self.repo.check_orders(run_id, platform.orders),
                    lambda: self.repo.navigation_guard(run_id, platform.orders, key, args),
                    lambda: self.repo.capture_guard(run_id, platform.orders, key),
                    lambda: self.repo.effect_guard(
                        run_id, platform.orders, approval_id, args["text"]
                    ),
                )
            elif action == "observe_browser":
                result = self.browser.observe(state["conversation_id"])
                if result.get("requires_human"):
                    result = dict(
                        ok=True,
                        page_type="等待验证",
                        requires_human=True,
                        resume_orders=True,
                        summary="需要本人登录或验证，未读取页面内容。",
                    )
                elif result.get("page_type") in PAGES:
                    cid = state["conversation_id"]
                    result["order"] = order_fields(result)
                    with self.repo.capture_guard(run_id, self._target(state), key) as enabled:
                        if enabled:
                            image = self.browser.screenshot(cid, result["snapshot"])
                            try:
                                result["evidence"] = archive(self.directory, cid, result, image)
                            except OSError:
                                raise BrowserUnavailable("无法保存证据，请检查本地存储") from None
            elif action == "browser_action":
                result = self.browser.action(
                    state["conversation_id"],
                    args,
                    lambda: self.repo.navigation_guard(run_id, self._target(state), key, args),
                )
            elif action == "send_message":
                result = self.browser.send(
                    state["conversation_id"],
                    args["text"],
                    lambda: self.repo.effect_guard(
                        run_id, self._target(state), approval_id, args["text"]
                    ),
                )
            else:
                raise DomainError("unknown_tool", "不支持的工具", 403)
            self.repo.record_result(key, result)
            return self._browser_state(action, result)
        except StaleView as error:
            self.repo.record_result(
                key, dict(ok=False, code="stale_view", summary=str(error)), status="failed"
            )
            if state.get("recoveries", 0) >= 2:
                raise DomainError("unstable_view", "页面反复变化，请人工核实", 409) from None
            return {"recoveries": state.get("recoveries", 0) + 1, "browser_state": "stale"}
        except BrowserEffectUnknown as error:
            self.repo.record_result(key, {"ok": False, "summary": str(error)}, status="unknown")
            raise EffectUnknown(str(error)) from None
        except (BrowserUnavailable, BrowserRejected) as error:
            self.repo.record_result(key, {"ok": False, "summary": str(error)}, status="failed")
            raise DomainError("browser_assistance_required", str(error), 409) from None
        except DomainError as error:
            self.repo.record_result(key, {"ok": False, "summary": error.message}, status="failed")
            if action in {"observe_browser", "send_message", "browser_action"}:
                raise
        return {}

    @staticmethod
    def _browser_state(action, result):
        if action == "observe_browser":
            if result.get("waiting_reply"):
                return {"browser_state": "waiting_reply"}
            if result.get("page_type") == "等待登录" and result.get("requires_human"):
                return {"browser_state": "login"}
            return {"browser_state": "handoff" if result.get("requires_human") else "observed"}
        if action in {"browser_action", "send_message"}:
            return {"browser_state": "changed"}
        return {}
