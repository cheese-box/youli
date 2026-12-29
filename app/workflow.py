import sqlite3
import threading
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.storage import DomainError, SimulationExecutor, Store


class RoundState(TypedDict, total=False):
    round_id: str
    approved: bool
    blocked: bool
    stop: bool
    reason: str


class Workflow:
    def __init__(self, directory: Path, store: Store):
        self.store = store
        self.directory = directory
        self.executor = SimulationExecutor(self.store)
        self._lock = threading.Lock()
        self._graph = None
        self.connection = None

    @property
    def graph(self):
        """只有 M0 联调任务才需要模拟图和独立的检查点。"""
        with self._lock:
            if self._graph is None:
                connection = sqlite3.connect(
                    self.directory / "checkpoints.sqlite3", check_same_thread=False
                )
                try:
                    connection.execute("PRAGMA journal_mode=WAL")
                    self.checkpointer = SqliteSaver(connection)
                    self.checkpointer.setup()
                    self._graph = self._build_graph()
                except Exception:
                    connection.close()
                    raise
                self.connection = connection
            return self._graph

    def _build_graph(self):
        graph = StateGraph(RoundState)
        graph.add_node("approval", self._approval)
        graph.add_node("inspect", lambda state: self._execute(state, 0))
        graph.add_node("takeover", self._takeover)
        graph.add_node("send", lambda state: self._execute(state, 1))
        graph.add_node("blocked", self._blocked)
        graph.add_node("evaluate", self._evaluate)
        graph.add_edge(START, "approval")
        graph.add_conditional_edges(
            "approval", lambda state: "inspect" if state["approved"] else END
        )
        graph.add_conditional_edges("inspect", self._after_inspect)
        graph.add_conditional_edges(
            "takeover",
            lambda state: (
                END if state.get("stop") else ("blocked" if state.get("blocked") else "send")
            ),
        )
        graph.add_conditional_edges(
            "send", lambda state: "blocked" if state["blocked"] else "evaluate"
        )
        graph.add_edge("blocked", END)
        graph.add_edge("evaluate", END)
        return graph.compile(checkpointer=self.checkpointer)

    @staticmethod
    def _config(round_id):
        return {"configurable": {"thread_id": round_id}}

    def _approval(self, state):
        detail = self.store.round_detail(state["round_id"])
        decision = interrupt(
            {
                "kind": "approval",
                "message": "请审核本轮方案与授权范围",
                "round_id": detail["id"],
                "plan": detail["plan"],
            }
        )
        return {"approved": self.store.decide(detail["id"], decision), "blocked": False}

    def _execute(self, state, action_index):
        round_id = state["round_id"]
        task = self.store.round_detail(round_id)
        try:
            self.executor.perform(round_id, task["plan"]["actions"][action_index])
            return {"blocked": False}
        except DomainError as error:
            if error.status_code != 403:
                raise
            self.store.pause(round_id, error.message, "authorization_block")
            return {"blocked": True, "reason": error.message}

    def _after_inspect(self, state):
        if state["blocked"]:
            return "blocked"
        task = self.store.round_detail(state["round_id"])
        return "send" if task["plan"]["obstacle"] == "none" else "takeover"

    def _takeover(self, state):
        round_id = state["round_id"]
        task = self.store.round_detail(round_id)
        reasons = {
            "captcha": "遇到验证码，请手动处理后恢复",
            "login_expired": "登录已过期，请手动登录后恢复",
            "human_service": "需要人工客服介入，请接管后恢复",
            "unexpected_page": "遇到异常页面，请检查后恢复",
        }
        reason = reasons[task["plan"]["obstacle"]]
        self.store.pause(round_id, reason)
        decision = interrupt({"kind": "takeover", "message": reason, "round_id": round_id})
        if decision["action"] == "stop":
            self.store.finish(round_id, False, decision["note"])
            return {"stop": True}
        try:
            self.store.resume(round_id, decision["note"])
            return {"stop": False, "blocked": False}
        except DomainError as error:
            if error.status_code != 403:
                raise
            self.store.pause(round_id, error.message, "authorization_block")
            return {"stop": False, "blocked": True, "reason": error.message}

    def _blocked(self, state):
        decision = interrupt(
            {
                "kind": "authorization_block",
                "message": state["reason"],
                "round_id": state["round_id"],
            }
        )
        self.store.finish(state["round_id"], False, decision["note"])
        return {}

    def _evaluate(self, state):
        round_id = state["round_id"]
        self.store.await_evaluation(round_id)
        result = interrupt(
            {
                "kind": "evaluation",
                "message": "模拟执行已结束，请确认是否达到本轮目标",
                "round_id": round_id,
            }
        )
        self.store.finish(round_id, result["outcome"] == "reached", result["note"])
        return {}

    def start_round(self, case_id, payload):
        with self.store.lock:
            round_id = self.store.create_round(case_id, payload)
            self.graph.invoke({"round_id": round_id}, self._config(round_id))
            return self.detail(round_id)

    def detail(self, round_id):
        with self.store.lock:
            result = self.store.round_detail(round_id)
            snapshot = self.graph.get_state(self._config(round_id))
            result["pending"] = snapshot.interrupts[0].value if snapshot.interrupts else None
            return result

    def transition(self, round_id, expected_kinds, payload):
        # 同一进程内串行处理决定与执行，防止重复点击并发恢复同一 checkpoint。
        with self.store.lock:
            detail = self.detail(round_id)
            pending = detail["pending"]
            if pending is None or pending["kind"] not in expected_kinds:
                raise DomainError("invalid_transition", "当前状态不允许此操作")
            self.graph.invoke(Command(resume=payload), self._config(round_id))
            return self.detail(round_id)

    def close(self):
        if self.connection is not None:
            self.connection.close()
