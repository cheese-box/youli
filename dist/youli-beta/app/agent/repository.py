import re
from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import select

from app.agent.context import recent_history
from app.agent.models import Approval, Conversation, Message, Receipt, Run
from app.agent.order_surface import OPERATIONS, search_allowed
from app.storage import DomainError, fingerprint, serialize

FOLLOWUPS = (
    "请问目前的处理进度如何？",
    "请问还需要补充哪些材料？",
    "请问预计多久能有处理结果？",
    "请问下一步应该如何办理？",
)


def contact_state(result):
    """对话身份与最后一条商家回复分别绑定，页面其他变化不算新回复。"""
    if result.get("recipient_id"):
        return result["recipient_id"], result.get("reply", "")
    order = result.get("order") or {}
    number = order.get("order_number")
    seller = order.get("seller")
    if not (number and seller and result.get("url") and result.get("page_type") == "客服会话"):
        return "", ""
    replies = re.findall(r"(?m)^(?:客服|卖家)[：:][ \t]*(.+)$", result.get("text", ""))
    peer = fingerprint([result["url"], result.get("active_tab"), number, seller])
    return peer, replies[-1].strip() if replies else ""


class RunStopped(Exception):
    pass


class EffectUnknown(Exception):
    pass


class AgentRepository:
    def __init__(self, store):
        self.store = store

    def conversation(self, session, conversation_id):
        row = session.get(Conversation, conversation_id)
        if row is None:
            raise DomainError("not_found", "对话不存在", 404)
        return row

    def active(self, session, run_id):
        run = session.get(Run, run_id)
        if run is None:
            raise RunStopped()
        conversation = self.conversation(session, run.conversation_id)
        if conversation.active_run_id != run_id or run.status in {
            "stopped",
            "completed",
            "paused",
            "failed",
            "interrupted",
        }:
            raise RunStopped()
        return conversation, run

    def add_message(self, session, conversation_id, key, role, kind, content, data=None):
        previous = session.scalar(
            select(Message).where(Message.conversation_id == conversation_id, Message.key == key)
        )
        if previous is None:
            session.add(
                Message(
                    conversation_id=conversation_id,
                    key=key,
                    role=role,
                    kind=kind,
                    content=content,
                    data=data or {},
                    created_at=self.store.clock(),
                )
            )

    def create_conversation(self, text):
        with self.store.transaction() as session:
            now = self.store.clock()
            row = Conversation(
                id=str(uuid4()),
                title=text[:36],
                status="idle",
                facts={"description": text},
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            return row.id

    def list_conversations(self):
        with self.store.transaction() as session:
            return [
                serialize(row)
                for row in session.scalars(
                    select(Conversation).order_by(Conversation.updated_at.desc())
                )
            ]

    def detail(self, conversation_id):
        with self.store.transaction() as session:
            row = self.conversation(session, conversation_id)
            result = serialize(row)
            result["messages"] = [
                serialize(item)
                for item in session.scalars(
                    select(Message)
                    .where(Message.conversation_id == conversation_id)
                    .order_by(Message.id.desc())
                    .limit(100)
                )
            ][::-1]
            result["approvals"] = [
                serialize(item)
                for item in session.scalars(
                    select(Approval)
                    .where(Approval.conversation_id == conversation_id)
                    .order_by(Approval.created_at)
                )
            ]
            result["pending"] = next(
                (
                    item
                    for item in reversed(result["approvals"])
                    if item["status"] == "pending" and item["run_id"] == row.active_run_id
                ),
                None,
            )
            run = session.get(Run, row.active_run_id) if row.active_run_id else None
            grant = (
                self.plan(session, run.id, required=False)
                if run and run.status == "paused"
                else None
            )
            result["paused_plan"] = (
                {"id": grant.id, "expires_at": grant.expires_at, "goal": grant.proposal["goal"]}
                if grant and grant.expires_at > self.store.clock()
                else None
            )
            result["receipts"] = [
                serialize(item)
                for item in session.scalars(
                    select(Receipt)
                    .where(Receipt.conversation_id == conversation_id)
                    .order_by(Receipt.created_at.desc())
                    .limit(60)
                )
            ][::-1]
            return result

    def revoke(self, session, conversation_id):
        for grant in session.scalars(
            select(Approval).where(
                Approval.conversation_id == conversation_id,
                Approval.status.in_(["approved", "pending"]),
            )
        ):
            grant.status = "revoked"

    def pause(self, run_id, step, question, target):
        """保留原授权、已用次数和步骤序号。等待用户期间禁止执行工具。"""
        with self.store.transaction() as session:
            row, run = self.active(session, run_id)
            if not self.plan(session, run_id, required=False):
                return False
            self.guard(session, run_id, target)
            row.status = "awaiting_user"
            run.status = "paused"
            row.updated_at = self.store.clock()
            self.add_message(
                session,
                row.id,
                f"{run_id}:pause:{step}",
                "assistant",
                "text",
                question,
                {"pause_step": step},
            )
            return True

    def waiting(self, cid, run_id, step):
        with self.store.transaction() as session:
            row = self.conversation(session, cid)
            if row.active_run_id != run_id or row.status != "awaiting_user":
                return False
            grant = self.plan(session, run_id, required=False)
            last = session.scalar(
                select(Message)
                .where(Message.conversation_id == cid)
                .order_by(Message.id.desc())
                .limit(1)
            )
            return bool(
                grant
                and grant.expires_at > self.store.clock()
                and last
                and last.data.get("pause_step") == step
            )

    def resume(self, cid, text, target, environment, expected=None):
        with self.store.transaction() as session:
            row = self.conversation(session, cid)
            run = session.get(Run, row.active_run_id) if row.active_run_id else None
            if not run or run.status != "paused" or row.status != "awaiting_user":
                return None
            last = session.scalar(
                select(Message)
                .where(Message.conversation_id == cid)
                .order_by(Message.id.desc())
                .limit(1)
            )
            step = last.data.get("pause_step") if last else None
            if not step or (expected and expected != (run.id, step)):
                return None
            run.status = "queued"
            try:
                _, grant = self.guard(session, run.id, target)
                if grant.proposal.get("environment") != environment:
                    raise DomainError("scope", "运行环境已变化")
            except DomainError:
                run.status = "completed"
                run.finished_at = self.store.clock()
                self.revoke(session, cid)
                return None
            row.status = "queued"
            row.updated_at = self.store.clock()
            row.error = None
            if text is not None:
                self.add_message(session, cid, f"{run.id}:answer:{step}", "user", "text", text)
            return run.id, step

    def new_run(self, conversation_id, text=None):
        with self.store.transaction() as session:
            row = self.conversation(session, conversation_id)
            if row.status in {"queued", "working", "awaiting_approval"}:
                raise DomainError("agent_busy", "请先处理授权卡片或停止当前任务")
            if row.active_run_id:
                prior = session.get(Run, row.active_run_id)
                if prior and prior.status == "paused":
                    prior.status = "completed"
                    prior.finished_at = self.store.clock()
            self.revoke(session, conversation_id)
            run_id = str(uuid4())
            session.add(
                Run(
                    id=run_id,
                    conversation_id=conversation_id,
                    status="queued",
                    created_at=self.store.clock(),
                )
            )
            row.active_run_id = run_id
            row.status = "queued"
            row.error = None
            row.updated_at = self.store.clock()
            if text is not None:
                self.add_message(session, conversation_id, run_id + ":user", "user", "text", text)
            return run_id

    def user_texts(self, conversation_id):
        with self.store.transaction() as session:
            return list(
                session.scalars(
                    select(Message.content)
                    .where(
                        Message.conversation_id == conversation_id,
                        Message.role == "user",
                        Message.kind == "text",
                    )
                    .order_by(Message.id.desc())
                    .limit(20)
                )
            )

    def check_orders(self, run_id, target):
        with self.store.transaction() as session:
            _, grant = self.guard(session, run_id, target)
            if grant.proposal.get("access") not in {"market_readonly", "market_contact"}:
                raise DomainError("wrong_scope", "需重新确认平台操作范围", 403)
            answers = session.scalars(
                select(Message.content)
                .where(
                    Message.conversation_id == grant.conversation_id,
                    Message.key.like(run_id + ":answer:%"),
                )
                .order_by(Message.id.desc())
            )
            selection = next(
                (
                    text
                    for text in answers
                    if re.search(r"尾号|后四位|末四位|\d{6,32}|^\d{4}$|\d{4}[-/年]", text)
                ),
                "",
            )
            return {**grant.proposal, "_grant_id": grant.id, "selection": selection}

    def last_browser_result(self, run_id):
        with self.store.transaction() as session:
            receipts = session.scalars(
                select(Receipt).where(
                    Receipt.run_id == run_id,
                    Receipt.name == "browser_use",
                    Receipt.status == "succeeded",
                )
            )
            last = max(receipts, key=lambda r: int(r.id.rsplit(":", 1)[1]), default=None)
            return last.result if last else {}

    def working(self, run_id):
        with self.store.transaction() as session:
            row, run = self.active(session, run_id)
            row.status = run.status = "working"

    def context(self, run_id, target):
        with self.store.transaction() as session:
            row, _ = self.active(session, run_id)
            messages = (
                select(Message).where(Message.conversation_id == row.id).order_by(Message.id.desc())
            )
            latest = session.scalar(
                messages.where(Message.role == "user", Message.kind == "text").limit(1)
            )
            history = recent_history(
                session.scalars(messages.where(Message.kind != "activity").limit(32)), run_id
            )
            grant = self.plan(session, run_id, required=False)
            current = None
            can_send = False
            followups = []
            if grant and grant.expires_at > self.store.clock():
                current = {
                    "proposal": {
                        k: v
                        for k, v in grant.proposal.items()
                        if k not in {"facts_hash", "shared_values"}
                    },
                    "uses": grant.uses,
                    "expires_at": grant.expires_at,
                }
                observed = self.observation(session, grant)
                can_send = bool(
                    observed
                    and grant.uses < grant.proposal["message_limit"]
                    and (
                        grant.proposal.get("access") != "market_contact"
                        or observed.result.get("recipient_id")
                    )
                )
                if can_send:
                    followups = self.available_followups(session, grant, observed)
            receipts = sorted(
                session.scalars(select(Receipt).where(Receipt.run_id == run_id)),
                key=lambda r: int(r.id.rsplit(":", 1)[1]),
            )
            memory = {}
            if current and grant.proposal.get("page_access"):
                actions = [r for r in receipts if r.arguments.get("_plan_id") == grant.id]
                pages = [r.result for r in actions if r.result.get("page_key")]
                memory = {
                    "visited": len({v["page_key"] for v in pages}),
                    "repeated": pages[-1]["repeated"] if pages else 0,
                    "attempts": [
                        {
                            "action": r.result.get("action_label", r.arguments["operation"]),
                            "query": r.arguments.get("text", ""),
                            "status": r.status,
                        }
                        for r in actions
                        if r.name == "browser_action"
                    ],
                }
            return {
                "order_memory": memory,
                "case": row.facts,
                "latest_user_message": latest.content if latest else "",
                "progress": [
                    {
                        "step": r.id.rsplit(":", 1)[-1],
                        "tool": r.name,
                        "status": r.status,
                        "page": r.result.get("page_type"),
                        "order": r.result.get("order"),
                        "evidence": r.result.get("evidence", {}).get("id"),
                        "summary": r.result.get("summary", "")[:100],
                    }
                    for r in receipts[-12:]
                ],
                "browser_target": target,
                "current_plan": current,
                "can_request_message": can_send,
                "routine_followups": followups,
                "history": history,
            }

    def notice(self, run_id, step, text, action, model=None):
        if not text:
            return
        with self.store.transaction() as session:
            row, _ = self.active(session, run_id)
            self.add_message(
                session,
                row.id,
                f"{run_id}:{step}:notice",
                "assistant",
                "activity",
                text,
                {"action": action, **({"model": model} if model else {})},
            )

    def report_missing_observation(self, run_id, step):
        with self.store.transaction() as session:
            row, _ = self.active(session, run_id)
            summary = "尚未申请发送。请先读取本轮页面，再根据最新回复判断是否需要发送。"
            self.add_message(
                session,
                row.id,
                f"{run_id}:{step}:blocked",
                "tool",
                "tool_result",
                summary,
                {
                    "tool": "send_message",
                    "result": {"ok": False, "code": "observation_required", "summary": summary},
                },
            )

    def update_case(self, run_id, facts):
        with self.store.transaction() as session:
            row, _ = self.active(session, run_id)
            if self.plan(session, run_id, required=False):
                raise DomainError("replan_needed", "修改已授权案件信息前必须重新制定方案", 403)
            supplied = "\n".join(
                session.scalars(
                    select(Message.content).where(
                        Message.conversation_id == row.id,
                        Message.role == "user",
                        Message.kind == "text",
                    )
                )
            )
            for key in ("order_number", "purchase_date", "amount", "seller"):
                if key in facts and facts[key] not in supplied:
                    raise DomainError(
                        "unverified_fact", "订单、金额、日期和商家字段须来自用户已提交的原文", 403
                    )
            row.facts = {**row.facts, **facts}
            row.updated_at = self.store.clock()
            return {"ok": True, "facts": row.facts}

    def finish(self, run_id, text, status="awaiting_user", failed=False):
        with self.store.transaction() as session:
            row, run = self.active(session, run_id)
            self.revoke(session, row.id)
            row.status = status
            row.error = text if failed else None
            row.updated_at = self.store.clock()
            run.status = "failed" if failed else "completed"
            run.finished_at = self.store.clock()
            self.add_message(
                session,
                row.id,
                run_id + ":finish",
                "assistant",
                "error" if failed else "text",
                text,
            )

    def stop(self, conversation_id):
        with self.store.transaction() as session:
            row = self.conversation(session, conversation_id)
            run = session.get(Run, row.active_run_id) if row.active_run_id else None
            if run:
                run.status = "stopped"
                run.finished_at = self.store.clock()
            self.revoke(session, conversation_id)
            row.status = "stopped"
            row.updated_at = self.store.clock()
            self.add_message(
                session,
                row.id,
                str(uuid4()),
                "assistant",
                "text",
                "任务已停止，未完成的授权已撤销。已发出的请求无法撤回；可以补充要求后重新开始。",
            )

    def plan(self, session, run_id, required=True):
        grant = session.scalar(
            select(Approval)
            .where(
                Approval.run_id == run_id, Approval.kind == "plan", Approval.status == "approved"
            )
            .order_by(Approval.created_at.desc())
            .limit(1)
        )
        if grant is None and required:
            raise DomainError("approval_required", "请先批准本轮方案", 403)
        return grant

    def guard(self, session, run_id, target):
        row, _ = self.active(session, run_id)
        grant = self.plan(session, run_id)
        if grant.expires_at <= self.store.clock():
            raise DomainError("approval_expired", "本轮授权已过期，需要重新制定方案", 403)
        if fingerprint(grant.proposal) != grant.digest:
            raise DomainError("plan_changed", "方案内容发生变化，需要重新授权", 403)
        if grant.proposal["target_url"] != target:
            raise DomainError("target_changed", "目标页面超出授权范围", 403)
        if grant.proposal["facts_hash"] != fingerprint(row.facts):
            raise DomainError("facts_changed", "案件信息已改变，需要重新授权", 403)
        return row, grant

    @staticmethod
    def observation(session, grant):
        # 使用运行步数，避免同一时刻多个回执排序不确定。
        rows = session.scalars(
            select(Receipt).where(
                Receipt.run_id == grant.run_id,
                Receipt.name.in_(["observe_browser", "browser_action"]),
                Receipt.arguments["_plan_id"].as_string() == grant.id,
                Receipt.arguments["_after_sends"].as_integer() == grant.uses,
            )
        )
        latest = max(rows, key=lambda r: int(r.id.rsplit(":", 1)[1]), default=None)
        pause = session.scalar(
            select(Message)
            .where(
                Message.conversation_id == grant.conversation_id,
                Message.key.like(grant.run_id + ":pause:%"),
            )
            .order_by(Message.id.desc())
            .limit(1)
        )
        if latest and pause and int(latest.id.rsplit(":", 1)[-1]) <= pause.data["pause_step"]:
            return None
        if (
            latest
            and latest.name == "observe_browser"
            and latest.status == "succeeded"
            and not latest.result.get("requires_human")
        ):
            return latest
        return None

    @staticmethod
    def available_followups(session, grant, observed):
        recipient, reply = contact_state(observed.result)
        if (
            not grant.uses
            or not recipient
            or not reply
            or not grant.proposal.get("routine_followups")
        ):
            return []
        sent = list(
            session.scalars(
                select(Approval)
                .where(
                    Approval.run_id == grant.run_id,
                    Approval.kind == "message",
                    Approval.status == "consumed",
                    Approval.proposal["plan_id"].as_string() == grant.id,
                )
                .order_by(Approval.step)
            )
        )
        if len(sent) != grant.uses or sent[0].proposal.get("automatic"):
            return []
        for message in sent:
            p = message.proposal
            if (
                fingerprint(p) != message.digest
                or p.get("recipient_id") != recipient
                or p.get("reply_hash") == fingerprint(reply)
            ):
                return []
        last = session.get(Receipt, f"{grant.run_id}:{sent[-1].step}")
        if not last or last.status != "succeeded":
            return []
        used = {a.proposal["text"] for a in sent}
        return [s for s in FOLLOWUPS if s in grant.proposal["routine_followups"] and s not in used]

    def check_message(self, session, grant, message_id, text):
        approval = session.get(Approval, message_id) if message_id else None
        if (
            approval is None
            or approval.kind != "message"
            or approval.run_id != grant.run_id
            or approval.status != "approved"
            or approval.expires_at <= self.store.clock()
            or fingerprint(approval.proposal) != approval.digest
            or approval.proposal.get("plan_id") != grant.id
            or approval.proposal.get("target_url") != grant.proposal["target_url"]
            or approval.proposal.get("text") != text
        ):
            raise DomainError("message_changed", "消息批准检查失败，未发送", 403)
        return approval

    def request_approval(self, run_id, step, kind, arguments, target):
        with self.store.transaction() as session:
            row, run = self.active(session, run_id)
            existing = session.scalar(
                select(Approval).where(
                    Approval.run_id == run_id, Approval.step == step, Approval.kind == kind
                )
            )
            if existing:
                # 已提交的节点在检查点重放时不覆盖用户决定。
                return serialize(existing)
            if kind == "plan":
                if arguments["target_url"] != target:
                    raise DomainError("target_not_allowed", "模型提出的目标页面未被配置允许", 403)
                if any(key not in row.facts for key in arguments["shared_facts"]):
                    raise DomainError("unknown_facts", "方案包含尚未提供的信息，请先补全案件", 403)
                self.revoke(session, row.id)
                proposal = {
                    **arguments,
                    "routine_followups": list(FOLLOWUPS)
                    if arguments.get("access") != "browser_use" and arguments["message_limit"] > 1
                    else [],
                    "facts_hash": fingerprint(row.facts),
                    "shared_values": {key: row.facts[key] for key in arguments["shared_facts"]},
                }
                expires = self.store.clock() + arguments["ttl_seconds"]
            else:
                _, grant = self.guard(session, run_id, target)
                if grant.uses >= grant.proposal["message_limit"]:
                    raise DomainError("message_limit", "本轮发送次数已用完，请重新制定方案", 403)
                for key in ("order_number", "purchase_date", "amount", "seller"):
                    value = row.facts.get(key, "")
                    if (
                        key not in grant.proposal["shared_facts"]
                        and len(value) >= 2
                        and value in arguments["text"]
                    ):
                        raise DomainError(
                            "disclosure_scope", "消息包含未获本轮授权披露的案件字段", 403
                        )
                observed = self.observation(session, grant)
                if observed is None:
                    raise DomainError("observation_required", "发送前需要先读取本轮页面", 403)
                recipient, reply = contact_state(observed.result)
                if grant.proposal.get("access") == "market_contact" and not recipient:
                    raise DomainError("recipient_required", "无法核实接收方，未发送", 403)
                current_order = observed.result.get("order", {}).get("order_number")
                if current_order:
                    previous = session.scalars(
                        select(Receipt).where(
                            Receipt.run_id == run_id,
                            Receipt.name == "observe_browser",
                            Receipt.arguments["_plan_id"].as_string() == grant.id,
                            Receipt.status == "succeeded",
                        )
                    )
                    details = [r for r in previous if r.result.get("page_type") == "订单详情"]
                    if details:
                        latest = max(details, key=lambda r: int(r.id.rsplit(":", 1)[1]))
                        expected = latest.result.get("order", {}).get("order_number")
                        if expected and expected != current_order:
                            raise DomainError(
                                "order_changed", "客服与订单详情编号不一致，未发送", 403
                            )
                proposal = {
                    "text": arguments["text"],
                    "target_url": target,
                    "plan_id": grant.id,
                    "observation_id": observed.id,
                    "page_url": observed.result.get("chat_url")
                    or observed.result.get("url", target),
                    "recipient": observed.result.get("recipient")
                    or observed.result.get("order", {}).get("seller"),
                    "recipient_id": recipient,
                    "reply_hash": fingerprint(reply),
                    "automatic": bool(
                        recipient
                        and grant.proposal.get("access") == "market_contact"
                        and grant.proposal.get("autonomous_contact")
                    )
                    or arguments["text"] in self.available_followups(session, grant, observed),
                    "routine_followups": grant.proposal.get("routine_followups", [])
                    if recipient and grant.uses + 1 < grant.proposal["message_limit"]
                    else [],
                }
                expires = min(grant.expires_at, self.store.clock() + 600)
            approval = Approval(
                id=str(uuid4()),
                conversation_id=row.id,
                run_id=run_id,
                step=step,
                kind=kind,
                proposal=proposal,
                digest=fingerprint(proposal),
                status="approved" if proposal.get("automatic") else "pending",
                expires_at=expires,
                uses=0,
                created_at=self.store.clock(),
            )
            session.add(approval)
            if not proposal.get("automatic"):
                row.status = run.status = "awaiting_approval"
            session.flush()
            self.add_message(
                session,
                row.id,
                f"{run_id}:{step}:approval",
                "assistant",
                "approval",
                "请审核本轮维权方案"
                if kind == "plan"
                else "按已授权方案跟进"
                if proposal.get("automatic")
                else "请确认发送以下内容",
                {"request_id": approval.id, "kind": kind, "proposal": proposal},
            )
            return serialize(approval)

    def check_pending(self, conversation_id, request_id):
        with self.store.transaction() as session:
            row = self.conversation(session, conversation_id)
            approval = session.get(Approval, request_id)
            if (
                approval is None
                or approval.conversation_id != conversation_id
                or approval.run_id != row.active_run_id
                or approval.status != "pending"
                or row.status != "awaiting_approval"
            ):
                raise DomainError("stale_approval", "该授权请求已处理或已失效")
            return approval.run_id

    def resolve(self, run_id, request_id, approved):
        with self.store.transaction() as session:
            row, run = self.active(session, run_id)
            approval = session.get(Approval, request_id)
            if approval is None or approval.run_id != run_id:
                raise DomainError("stale_approval", "授权请求不属于当前任务")
            if approval.status in {"approved", "consumed", "rejected"}:
                return approval.status != "rejected"
            if approval.status != "pending" or fingerprint(approval.proposal) != approval.digest:
                raise DomainError("stale_approval", "授权内容已失效", 403)
            if approved and approval.expires_at <= self.store.clock():
                raise DomainError("approval_expired", "授权请求已过期，请停止本轮后重新开始", 403)
            approval.status = "approved" if approved else "rejected"
            row.status = run.status = "working"
            self.add_message(
                session,
                row.id,
                request_id + ":decision",
                "user",
                "decision",
                "已批准本次方案"
                if approved and approval.kind == "plan"
                else "已确认发送"
                if approved
                else "拒绝本次请求",
                {"request_id": request_id, "approved": approved},
            )
            return approved

    def reserve(self, run_id, step, name, arguments, target, message_id=None):
        key = f"{run_id}:{step}"
        with self.store.transaction() as session:
            row, _ = self.active(session, run_id)
            previous = session.get(Receipt, key)
            recorded = {**arguments, "_message_approval": message_id}
            if previous:
                if previous.name != name or any(
                    previous.arguments.get(k) != v for k, v in recorded.items()
                ):
                    raise DomainError("step_changed", "同一步骤的动作或参数已改变", 403)
                if previous.status == "succeeded":
                    return key, previous.result
                if name in {"send_message", "browser_use"}:
                    raise EffectUnknown("此前的发送结果不确定，不能自动重试，请人工核实")
            if name == "browser_use":
                _, grant = self.guard(session, run_id, target)
                if grant.proposal.get("access") != "browser_use":
                    raise DomainError("obsolete_plan", "请重新批准浏览器方案。", 403)
                recorded.update(_plan_id=grant.id)
            if name in {"observe_browser", "send_message", "browser_action"}:
                _, grant = self.guard(session, run_id, target)
                if grant.proposal.get("access") == "orders_readonly" and name != "observe_browser":
                    raise DomainError("wrong_scope", "本次只允许读取订单", 403)
                if grant.proposal.get("access") in {"market_readonly", "market_contact"} and (
                    (name == "send_message" and grant.proposal["access"] == "market_readonly")
                    or (name == "browser_action" and arguments["operation"] not in OPERATIONS)
                ):
                    raise DomainError("wrong_scope", "平台授权仅限只读导航", 403)
                recorded.update(_plan_id=grant.id, _after_sends=grant.uses)
                if name == "browser_action":
                    observed = self.observation(session, grant)
                    if (
                        previous
                        or not observed
                        or observed.result.get("snapshot") != arguments["snapshot"]
                    ):
                        raise DomainError("stale_observation", "请重新观察页面后操作", 403)
                    op = arguments["operation"]
                    if op in {"search", "hover", "wait", "read_next", "read_previous"} or (
                        op == "click" and grant.proposal.get("page_access")
                    ):
                        if not grant.proposal.get("page_access") or grant.proposal.get(
                            "access"
                        ) not in {"market_contact", "market_readonly"}:
                            raise DomainError("scope", "未授权页面操作", 403)
                        if op in {"search", "hover", "click"} and not any(
                            el.get("ref") == arguments["ref"] and el.get("operation", "click") == op
                            for el in observed.result.get("elements", [])
                        ):
                            raise DomainError("scope", "操作与页面控件不匹配", 403)
                        if op == "search" and not search_allowed(
                            grant.proposal["order_hint"], arguments["text"]
                        ):
                            raise DomainError(
                                "scope", "只能搜索已批准的商品关键词或完整订单号", 403
                            )
                    if arguments["operation"] == "fill" and arguments["text"] not in row.facts.get(
                        "description", ""
                    ):
                        raise DomainError("scope", "搜索仅限用户描述中的商品关键词", 403)
                    if arguments["operation"] == "fill" and any(
                        row.facts.get(k)
                        and row.facts[k] in arguments["text"]
                        and k not in grant.proposal["shared_facts"]
                        for k in ("order_number", "amount", "seller", "purchase_date")
                    ):
                        raise DomainError("scope", "搜索包含未授权字段", 403)
                    if (
                        arguments["operation"] == "fill"
                        and "description" not in grant.proposal["shared_facts"]
                    ):
                        raise DomainError("scope", "未授权使用描述搜索", 403)
                if name == "send_message":
                    approval = self.check_message(session, grant, message_id, arguments["text"])
                    if grant.uses >= grant.proposal["message_limit"]:
                        raise DomainError("message_limit", "本轮发送次数已用完", 403)
                    observed = self.observation(session, grant)
                    if (
                        approval.step != step
                        or observed is None
                        or approval.proposal.get("observation_id") != observed.id
                    ):
                        raise DomainError("stale_observation", "请重新观察页面并确认消息", 403)
                    grant.uses += 1
            if previous is None:
                session.add(
                    Receipt(
                        id=key,
                        conversation_id=row.id,
                        run_id=run_id,
                        name=name,
                        arguments=recorded,
                        status="started",
                        result={},
                        created_at=self.store.clock(),
                    )
                )
            return key, None

    @contextmanager
    def capture_guard(self, run_id, target, key):
        with self.store.transaction() as session:
            _, grant = self.guard(session, run_id, target)
            receipt = session.get(Receipt, key)
            if (
                not receipt
                or receipt.name != "observe_browser"
                or receipt.arguments.get("_plan_id") != grant.id
                or receipt.status != "started"
            ):
                raise DomainError("capture_scope", "取证授权已失效", 403)
            yield grant.proposal.get("capture_evidence", False)

    @contextmanager
    def navigation_guard(self, run_id, target, key, args):
        with self.store.transaction() as session:
            _, grant = self.guard(session, run_id, target)
            r = session.get(Receipt, key)
            if (
                not r
                or r.name != "browser_action"
                or r.status != "started"
                or r.arguments.get("_plan_id") != grant.id
                or any(r.arguments.get(k) != v for k, v in args.items())
            ):
                raise DomainError("stale_action", "页面操作授权已失效", 403)
            yield

    @contextmanager
    def effect_guard(self, run_id, target, message_id, text):
        # 点击与停止串行化。请求停止不会在点击前的校验之后偷偷改变权限。
        with self.store.transaction() as session:
            _, grant = self.guard(session, run_id, target)
            approval = self.check_message(session, grant, message_id, text)
            receipt = session.get(Receipt, f"{run_id}:{approval.step}")
            if (
                receipt is None
                or receipt.status != "started"
                or receipt.name != "send_message"
                or receipt.arguments.get("_message_approval") != message_id
                or receipt.arguments.get("_plan_id") != grant.id
                or receipt.arguments.get("text") != text
                or receipt.arguments.get("_after_sends") != grant.uses - 1
                or not 1 <= grant.uses <= grant.proposal["message_limit"]
            ):
                raise DomainError("reservation_required", "未找到有效的发送预留记录", 403)
            yield approval.proposal
            approval.status = "consumed"

    def record_result(self, key, result, status="succeeded"):
        with self.store.transaction() as session:
            receipt = session.get(Receipt, key)
            receipt.status = status
            receipt.result = result
            self.add_message(
                session,
                receipt.conversation_id,
                key + ":tool",
                "tool",
                "tool_result",
                result.get("summary", receipt.name),
                {"tool": receipt.name, "result": result},
            )

    def recover(self):
        with self.store.transaction() as session:
            for run in session.scalars(select(Run).where(Run.status.in_(["working", "queued"]))):
                row = self.conversation(session, run.conversation_id)
                run.status = row.status = "interrupted"
                row.error = "上次任务在执行中中断，授权已撤销。请核实页面结果后重新开始。"
                self.revoke(session, row.id)
                self.add_message(
                    session, row.id, run.id + ":recovery", "assistant", "error", row.error
                )
            for receipt in session.scalars(select(Receipt).where(Receipt.status == "started")):
                receipt.status = "unknown"
