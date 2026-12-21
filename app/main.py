"""Tomato AI Platform - application entry point."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

from . import db
from .config import settings
from .agent.refund import router as agent_router
from .control.api import router as control_router
from .control.prompts import router as prompts_router
from .evals.runner import router as evals_router
from .ui.admin import router as admin_router
from .evalhooks import router as eval_router
from .gateway.providers import provider_names
from .gateway.resilience import breaker_snapshot
from .gateway.router import router as gateway_router
from .traces import pipeline as traces
from .traces.api import router as traces_router

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init_schema()
    traces.start()
    yield


app = FastAPI(title="Tomato AI Platform", version="0.1.0", lifespan=lifespan)
app.include_router(gateway_router)
app.include_router(control_router)
app.include_router(traces_router)
app.include_router(eval_router)
app.include_router(prompts_router)
app.include_router(evals_router)
app.include_router(agent_router)
app.include_router(admin_router)


@app.get("/health")
async def health():
    db_ok = True
    try:
        await db.pool().fetchval("select 1")
    except Exception:
        db_ok = False
    return {
        "status": "ok" if db_ok else "degraded",
        "database": "ok" if db_ok else "down",
        "providers": provider_names(),
        "eval_hooks": settings.enable_eval_hooks,
        "circuits": breaker_snapshot(),
        "trace_pipeline": traces.stats(),
    }


@app.get("/", response_class=HTMLResponse)
async def index():
    names = ", ".join(provider_names()) or "none configured"
    return "<!doctype html><html><head><title>Tomato AI Platform</title>" \
        "<style>body{font-family:system-ui;max-width:720px;margin:60px auto;line-height:1.5}</style>" \
        "</head><body><h1>Tomato AI Platform</h1>" \
        "<p>An OpenAI-compatible LLM gateway for 40 product teams. Providers live: " + names + ".</p>" \
        "<ul><li><a href='/docs'>API docs</a></li><li><a href='/health'>Health</a></li></ul></body></html>"


@app.exception_handler(Exception)
async def unhandled(request, exc):
    logging.exception("unhandled error")
    return JSONResponse(status_code=500, content={"error": {"type": "internal_error", "message": str(exc)[:200]}})
