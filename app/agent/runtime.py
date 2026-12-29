import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.agent.browser import (
    BrowserUnavailable,
)
from app.agent.knowledge import Knowledge
from app.agent.platforms import PLATFORMS, ask, route_order
from app.agent.provider import CompatibleModel, ModelFailure
from app.agent.repository import AgentRepository, EffectUnknown, RunStopped
from app.agent.sdk_browser import SDKBrowser
from app.agent.settings import Settings
from app.storage import DomainError, fingerprint


class AgentState(TypedDict, total=False):
    run_id: str
    conversation_id: str
    step: int
    decision: dict
    message_approval_id: str
    recoveries: int
    observation_reminded: bool
    halt: bool
    route: str
    browser_state: str
    retry: bool
    browser_result: dict
    segment: int


class AgentRuntime:
    def __init__(self, store, directory, settings=None, model=None, browser=None):
        self.directory = directory
        self.settings = settings or Settings.load(directory / "model-config.json")
        self.repo = AgentRepository(store)
        self.model_override = model
        self.browser_override = browser
        self.model = model or CompatibleModel(self.settings)
        self._configure_browser()
        self.knowledge = Knowledge()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="youli-agent")
        self.jobs = {}
        self.closing = threading.Event()
        self.lock = threading.RLock()
        self.connection = sqlite3.connect(
            directory / "agent_checkpoints.sqlite3", check_same_thread=False
        )
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.checkpointer = SqliteSaver(self.connection)
        self.checkpointer.setup()
        self.graph = self._build()
        self.repo.recover()

    @staticmethod
    def config(run_id, max_steps=16):
        return {"configurable": {"thread_id": run_id}, "recursion_limit": max_steps * 5 + 20}

    def _build(self):
        graph = StateGraph(AgentState)
        graph.add_node("decide", self._decide)
        graph.add_node("tool", self._tool)
        graph.add_node("plan_approval", lambda state: self._approval(state, "plan"))
        graph.add_node("message_approval", lambda state: self._approval(state, "message"))
        graph.add_node("respond", self._respond)
        graph.add_edge(START, "decide")
        graph.add_conditional_edges(
            "decide",
            lambda state: {
                "propose_plan": "plan_approval",
                "send_message": "message_approval",
                "ask_user": "respond",
                "finish": "respond",
            }.get(state["decision"]["action"], "tool"),
        )
        graph.add_conditional_edges(
            "plan_approval", lambda state: END if state.get("halt") else "decide"
        )
        graph.add_conditional_edges("message_approval", self._after_message_approval)
        graph.add_edge("tool", "decide")
        graph.add_edge("respond", END)
        return graph.compile(checkpointer=self.checkpointer)

    @staticmethod
    def _after_message_approval(state):
        if state.get("halt"):
            return END
        return "tool" if state.get("message_approval_id") else "decide"

    def _target(self, state):
        if not self.settings.auto_platform:
            return self.settings.target_url
        platform = PLATFORMS.get(state.get("route"))
        return platform.orders if platform else ""

    def _allowed(self, state):
        if self.settings.auto_platform:
            target = self._target(state)
            return [target] if target else []
        return self.settings.approved_urls()

    def _environment(self):
        s = self.settings
        return fingerprint(
            [
                s.auto_platform,
                s.cdp_url,
                s.base_url,
                s.model_name,
                s.extra_urls,
                s.vision,
                s.autonomous_contact,
                s.navigation_selector,
                s.search_selector,
                s.input_selector,
                s.send_selector,
            ]
        )

    def _configure_browser(self):
        self.browser = self.browser_override or SDKBrowser(self.settings, self.directory)
        self.market = self.browser

    def _after_run(self, run_id):
        pass

    def _decide(self, state):
        run = state["run_id"]
        target = self._target(state)
        context = self.repo.context(run, target)
        step = state["step"] + 1
        if state.get("browser_state") == "reported":
            result = state["browser_result"]
            decision = (
                dict(action="finish", arguments={"summary": result["summary"]}, notice="")
                if result["outcome"] == "completed"
                else ask(result["summary"])
            )
        elif context["current_plan"]:
            decision = dict(
                action="browser_use", arguments={}, notice="browser-use 正在执行已批准的网页任务"
            )
        elif step - state.get("segment", 0) > self.settings.max_steps:
            decision = ask("请补充或调整目标后继续。")
        else:
            context.update(
                planner_only=True,
                allowed_pages=self._allowed(state),
                autonomous_contact=self.settings.autonomous_contact,
            )
            decision = self.model.decide(context).model_dump()
            if decision["action"] not in {
                "ask_user",
                "finish",
                "propose_plan",
                "update_case",
                "search_knowledge",
            }:
                raise ModelFailure("案件规划模型返回了不支持的动作。")
            if decision["action"] == "propose_plan":
                args = decision["arguments"]
                if not target or args["target_url"] != target:
                    raise ModelFailure("尚未确定本案的平台入口，请补充平台名称。")
                allow = bool(args.get("allow_messages") and self.settings.autonomous_contact)
                args.update(
                    access="browser_use",
                    allow_messages=allow,
                    message_limit=args["message_limit"] if allow else 0,
                    vision=self.settings.vision and args.get("capture_evidence", False),
                )
        self.repo.notice(
            run, step, decision["notice"], decision["action"], self.settings.model_name
        )
        return {"decision": decision, "step": step, "halt": False}

    def _approval(self, state, kind):
        if self.settings.auto_platform and (
            state.get("route") not in PLATFORMS
            or (
                kind == "plan"
                and state["decision"]["arguments"].get("access")
                not in {"market_readonly", "market_contact", "browser_use"}
            )
        ):
            raise DomainError("target_changed", "入口设置已改变，请重新发起查单", 403)
        try:
            approval = self.repo.request_approval(
                state["run_id"],
                state["step"],
                kind,
                {
                    **state["decision"]["arguments"],
                    "allowed_pages": self._allowed(state),
                    "environment": self._environment(),
                }
                if kind == "plan"
                else state["decision"]["arguments"],
                self._target(state),
            )
        except DomainError as error:
            if error.code == "observation_required" and not state.get("observation_reminded"):
                self.repo.report_missing_observation(state["run_id"], state["step"])
                return {"message_approval_id": "", "observation_reminded": True}
            self.repo.finish(state["run_id"], error.message + "。请补充要求后重新开始。")
            return {"halt": True}
        if kind == "message" and approval["proposal"].get("automatic"):
            return {
                "halt": False,
                "message_approval_id": approval["id"],
                "observation_reminded": False,
            }
        response = interrupt(
            {
                "request_id": approval["id"],
                "kind": kind,
                "proposal": approval["proposal"],
                "expires_at": approval["expires_at"],
            }
        )
        if response["request_id"] != approval["id"]:
            raise DomainError("stale_approval", "审批编号与当前请求不一致")
        allowed = self.repo.resolve(state["run_id"], approval["id"], response["approved"])
        if not allowed:
            if kind == "message" and self.repo.pause(
                state["run_id"],
                state["step"],
                "这条消息没有发送。请告诉我需要如何调整。",
                self._target(state),
            ):
                return {"halt": True}
            self.repo.finish(
                state["run_id"], "已拒绝本次请求，没有执行对应操作。请告诉我需要调整的地方。"
            )
            return {"halt": True}
        return {
            "halt": False,
            "message_approval_id": approval["id"] if kind == "message" else "",
            "observation_reminded": False,
            "browser_state": "approved",
        }

    def _tool(self, state):
        run = state["run_id"]
        action = state["decision"]["action"]
        args = state["decision"]["arguments"]
        target = self._target(state)
        if action not in {"browser_use", "update_case", "search_knowledge"}:
            raise DomainError(
                "obsolete_browser_action", "旧浏览器任务已失效，请重新制定方案。", 409
            )
        key, cached = self.repo.reserve(run, state["step"], action, args, target)
        if cached is not None:
            return (
                {"browser_state": "reported", "browser_result": cached}
                if action == "browser_use"
                else {}
            )
        try:
            if action == "update_case":
                result = self.repo.update_case(run, args["facts"])
            elif action == "search_knowledge":
                result = self.knowledge.search(**args)
            else:

                def check():
                    with self.repo.store.transaction() as session:
                        _, grant = self.repo.guard(session, run, target)
                        if grant.proposal.get("access") != "browser_use":
                            raise DomainError("obsolete_plan", "请重新批准 browser-use 方案。", 409)
                        return dict(grant.proposal)

                def report(index, actions, failed):
                    text = f"第 {index} 步 · {actions}" + (" · 工具报告异常" if failed else "")
                    self.repo.notice(
                        run, f"{state['step']}-sdk-{index}", text, "browser_use", "browser-use"
                    )

                context = self.repo.context(run, target)
                previous = self.repo.last_browser_result(run)
                result = self.browser.execute(
                    state["conversation_id"], run, check(), context, previous, check, report
                )
        except RunStopped:
            self.repo.record_result(
                key, {"ok": False, "summary": "任务已停止，已发出的动作请核实。"}, status="unknown"
            )
            raise
        except Exception as error:
            summary = (
                str(error)
                if isinstance(error, (BrowserUnavailable, DomainError))
                else f"browser-use 执行中断（{type(error).__name__}），请核对页面。"
            )
            self.repo.record_result(key, {"ok": False, "summary": summary}, status="failed")
            raise DomainError("browser_interrupted", summary, 409) from None
        self.repo.record_result(key, result)
        return (
            {"browser_state": "reported", "browser_result": result}
            if action == "browser_use"
            else {}
        )

    def _respond(self, state):
        decision = state["decision"]
        text = decision["arguments"].get("question") or decision["arguments"]["summary"]
        if decision["action"] == "ask_user" and self.repo.pause(
            state["run_id"], state["step"], text, self._target(state)
        ):
            run_id = state["run_id"]
            watch = self.market.logins.pop(run_id, None)
            if watch:
                threading.Thread(
                    target=self._wait_login,
                    args=(state["conversation_id"], run_id, state["step"], watch, self.market),
                    daemon=True,
                ).start()
            return {}
        self.repo.finish(state["run_id"], text)
        return {}

    def _wait_login(self, cid, run_id, step, watch, market):
        # 只观察原标签的地址。超时或其他标签完成登录时，用户仍可手动继续。
        for _ in range(150):
            if self.closing.wait(2) or market is not self.market:
                return
            if not self.repo.waiting(cid, run_id, step):
                return
            if market.login_complete(watch):
                with self.lock:
                    if self.closing.is_set() or market is not self.market:
                        return
                    if self._busy(cid):
                        continue
                    self.submit(cid, expected=(run_id, step))
                return

    def _drive(self, conversation_id, run_id, value):
        try:
            self.repo.working(run_id)
            self.graph.invoke(value, self.config(run_id, self.settings.max_steps * 4))
        except RunStopped:
            pass
        except ModelFailure as error:
            try:
                status = "needs_configuration" if self.settings.missing else "error"
                self.repo.finish(run_id, str(error), status=status, failed=True)
            except RunStopped:
                pass
        except (EffectUnknown, DomainError) as error:
            try:
                text = error.message if isinstance(error, DomainError) else str(error)
                self.repo.finish(run_id, text, status="interrupted", failed=True)
            except RunStopped:
                pass
        except Exception:
            try:
                self.repo.finish(
                    run_id,
                    "任务执行发生错误，已停止本轮。请查看已记录的动作并核实页面后重试。",
                    status="error",
                    failed=True,
                )
            except RunStopped:
                pass

        finally:
            self._after_run(run_id)

    def _schedule(self, conversation_id, run_id, value):
        job = self.pool.submit(self._drive, conversation_id, run_id, value)
        self.jobs[conversation_id] = job

        def release(done):
            with self.lock:
                if self.jobs.get(conversation_id) is done:
                    del self.jobs[conversation_id]

        job.add_done_callback(release)

    def _busy(self, conversation_id):
        job = self.jobs.get(conversation_id)
        return job is not None and not job.done()

    def submit(self, conversation_id, message=None, *, expected=None):
        with self.lock:
            if self._busy(conversation_id):
                raise DomainError("agent_busy", "Agent 正在处理本轮任务")
            if message and message.strip().rstrip("。！!") in {
                "停止",
                "不要继续",
                "取消",
                "停止操作",
                "终止任务",
                "停止任务",
                "撤销授权",
                "取消授权",
                "停止执行",
                "不要再执行",
                "取消任务",
                "别再操作",
            }:
                return self.stop(conversation_id)
            route = ""
            if self.settings.auto_platform:
                texts = self.repo.user_texts(conversation_id)
                route = route_order(([message] if message else []) + texts)
            resume = None
            if not message or not any(
                w in message
                for w in (
                    "重新规划",
                    "重新制定",
                    "更换平台",
                    "换个订单",
                    "另一个订单",
                    "更改诉求",
                    "不要继续",
                    "别继续",
                    "撤销授权",
                    "不允许",
                    "禁止",
                    "别操作",
                    "改为",
                    "新案件",
                    "不再",
                    "别再",
                    "停止",
                    "取消授权",
                    "不要截图",
                    "不截图",
                    "不要联系",
                    "不联系",
                    "别联系",
                    "禁止截图",
                    "别发",
                    "不发",
                    "不要发",
                    "禁止发",
                    "只查单",
                    "只找入口",
                )
            ):
                resume = self.repo.resume(
                    conversation_id,
                    message,
                    self._target({"route": route}),
                    self._environment(),
                    expected,
                )
            if expected and not resume:
                return None
            run_id, step = resume or (self.repo.new_run(conversation_id, message), 0)
            self._schedule(
                conversation_id,
                run_id,
                {
                    "run_id": run_id,
                    "conversation_id": conversation_id,
                    "step": step,
                    "route": route,
                    "retry": message is None,
                    "segment": step,
                    "browser_state": "resumed" if resume else "initial",
                    "message_approval_id": "",
                    "observation_reminded": False,
                    "recoveries": 0,
                    "halt": False,
                },
            )
        return self.detail(conversation_id)

    def create(self, message):
        return self.submit(self.repo.create_conversation(message), message)

    def approve(self, conversation_id, request_id, approved):
        with self.lock:
            if self._busy(conversation_id):
                raise DomainError("agent_busy", "Agent 正在处理本轮任务")
            run_id = self.repo.check_pending(conversation_id, request_id)
            snapshot = self.graph.get_state(self.config(run_id))
            if not snapshot.interrupts:
                raise DomainError("checkpoint_missing", "授权检查点不存在，请停止后重新开始")
            self._schedule(
                conversation_id,
                run_id,
                Command(resume={"request_id": request_id, "approved": approved}),
            )
        return self.detail(conversation_id)

    def stop(self, conversation_id):
        self.repo.stop(conversation_id)
        if isinstance(self.browser, SDKBrowser):
            self.browser.cancel(conversation_id)
        return self.detail(conversation_id)

    def detail(self, conversation_id):
        result = self.repo.detail(conversation_id)
        result["evidence"] = [
            r["result"]["evidence"]
            for r in result["receipts"]
            if r["status"] == "succeeded"
            and r["name"] in {"observe_browser", "browser_use"}
            and r["result"].get("evidence")
        ]
        with self.lock:
            result["busy"] = self._busy(conversation_id)
        return result

    def reload_settings(self):
        with self.lock:
            if any(not job.done() for job in self.jobs.values()):
                raise DomainError("agent_busy", "任务执行期间不能修改配置")
            if any(
                item["status"] == "awaiting_approval" for item in self.repo.list_conversations()
            ):
                raise DomainError("approval_pending", "请先停止待审批任务，再重新加载配置")
            self.model.close()
            self.browser.close()
            self.settings = Settings.load(self.directory / "model-config.json")
            self._configure_browser()
            self.model = self.model_override or CompatibleModel(self.settings)
            return self.settings.public()

    def save_model_config(self, values):
        with self.lock:
            if any(not job.done() for job in self.jobs.values()):
                raise DomainError("agent_busy", "任务执行期间不能修改配置")
            if any(item["status"] == "awaiting_approval" for item in self.repo.list_conversations()):
                raise DomainError("approval_pending", "请先处理待审批方案，再修改配置")
            Settings.save_model_config(
                self.directory / "model-config.json",
                model_name=values["model_name"],
                base_url=values["base_url"],
                api_key=values["api_key"] or self.settings.api_key,
            )
        return self.reload_settings()

    def close(self):
        self.closing.set()
        with self.lock:
            for conversation_id, job in self.jobs.items():
                if not job.done():
                    self.repo.stop(conversation_id)
        if isinstance(self.browser, SDKBrowser):
            self.browser.close()
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.model.close()
        self.browser.close()
        self.connection.close()
