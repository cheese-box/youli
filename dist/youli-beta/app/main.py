import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.agent.routes import router as agent_router
from app.agent.runtime import AgentRuntime
from app.schemas import (
    CaseInput,
    DecisionInput,
    EvaluationInput,
    PlanInput,
    ResumeInput,
    StopInput,
)
from app.storage import DomainError, Store
from app.workflow import Workflow


def create_app(
    data_dir=None,
    clock=time.time,
    agent_settings=None,
    agent_model=None,
    agent_browser=None,
    *,
    agent_runtime=AgentRuntime,
):
    directory = Path(
        data_dir
        or os.environ.get("YOULI_DATA_DIR")
        or Path(__file__).resolve().parent.parent / "data"
    )

    @asynccontextmanager
    async def lifespan(app):
        directory.mkdir(parents=True, exist_ok=True)
        store = Store(directory / "business.sqlite3", clock)
        app.state.workflow = Workflow(directory, store)
        try:
            app.state.agent = agent_runtime(
                store, directory, agent_settings, agent_model, agent_browser
            )
            yield
        finally:
            if hasattr(app.state, "agent"):
                app.state.agent.close()
            app.state.workflow.close()
            store.engine.dispose()

    application = FastAPI(
        title="有理消费维权 Agent",
        description="本地单用户消费维权 Agent；对话、模型工具循环、授权和浏览器执行。",
        version="0.2.0",
        lifespan=lifespan,
    )
    application.include_router(agent_router)
    application.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1", "[::1]", "testserver"],
    )

    @application.middleware("http")
    async def local_origin_check(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            own_origin = f"{request.url.scheme}://{request.url.netloc}"
            if (origin and origin != own_origin) or (
                request.headers.get("sec-fetch-site") == "cross-site"
            ):
                return JSONResponse(
                    status_code=403,
                    content={"detail": {"code": "cross_origin", "message": "禁止跨站写入"}},
                )
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @application.exception_handler(DomainError)
    async def domain_error_handler(request, error):
        return JSONResponse(
            status_code=error.status_code,
            content={"detail": {"code": error.code, "message": error.message}},
        )

    @application.get("/ui/{asset}", include_in_schema=False)
    def ui_asset(asset: str):
        if asset not in {
            "theme.css",
            "workspace.css",
            "workspace.js",
            "icons.js",
            "mark.svg",
            "folio.svg",
            "auxiliary.css",
        }:
            return JSONResponse(status_code=404, content={"detail": "资源不存在"})
        return FileResponse(Path(__file__).parent / "static" / asset)

    @application.get("/", include_in_schema=False)
    def index():
        return FileResponse(Path(__file__).parent / "static" / "chat.html")

    @application.get("/cases", include_in_schema=False)
    def case_catalog():
        return FileResponse(Path(__file__).resolve().parents[1] / "案例目录" / "消费纠纷案例.html")

    @application.get("/debug", include_in_schema=False)
    def debug_index():
        return FileResponse(Path(__file__).parent / "static" / "index.html")

    @application.get("/demo/merchant", include_in_schema=False)
    def demo_merchant():
        return FileResponse(Path(__file__).parent / "static" / "merchant.html")

    @application.get("/health")
    def health():
        return {
            "status": "ok",
            "stage": "M2-development",
            "executor": "browser-use",
            "legacy_executor": "simulation",
        }

    @application.get("/api/cases")
    def list_cases(request: Request):
        return request.app.state.workflow.store.list_cases()

    @application.post("/api/cases", status_code=201)
    def create_case(payload: CaseInput, request: Request):
        return request.app.state.workflow.store.create_case(payload.model_dump())

    @application.get("/api/cases/{case_id}")
    def case_detail(case_id: str, request: Request):
        return request.app.state.workflow.store.case_detail(case_id)

    @application.post("/api/cases/{case_id}/rounds", status_code=201)
    def create_round(case_id: str, payload: PlanInput, request: Request):
        return request.app.state.workflow.start_round(case_id, payload.model_dump())

    @application.get("/api/rounds/{round_id}")
    def round_detail(round_id: str, request: Request):
        return request.app.state.workflow.detail(round_id)

    @application.post("/api/rounds/{round_id}/decision")
    def decide(round_id: str, payload: DecisionInput, request: Request):
        return request.app.state.workflow.transition(round_id, {"approval"}, payload.model_dump())

    @application.post("/api/rounds/{round_id}/resume")
    def resume(round_id: str, payload: ResumeInput, request: Request):
        return request.app.state.workflow.transition(
            round_id, {"takeover"}, {"action": "resume", **payload.model_dump()}
        )

    @application.post("/api/rounds/{round_id}/stop")
    def stop(round_id: str, payload: StopInput, request: Request):
        return request.app.state.workflow.transition(
            round_id,
            {"takeover", "authorization_block"},
            {"action": "stop", **payload.model_dump()},
        )

    @application.post("/api/rounds/{round_id}/evaluation")
    def evaluate(round_id: str, payload: EvaluationInput, request: Request):
        return request.app.state.workflow.transition(round_id, {"evaluation"}, payload.model_dump())

    return application


app = create_app()
