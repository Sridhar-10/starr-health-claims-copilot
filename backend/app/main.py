
import asyncio
import hmac
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.adjudication import router as adjudication_router
from app.api.claims import router as claims_router
from app.api.eval import router as eval_router
from app.core.config import settings
from app.core.deps import close_soap_client
from app.services import eval_service

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not settings.access_token:
        logger.warning("ACCESS_TOKEN is not set: the officer API is open to anyone who can reach it.")

    # Jobs interrupted by a restart are resumed, so a submission is never lost.
    app.state.job_tasks = set()
    for job_id in eval_service.incomplete_job_ids():
        task = asyncio.create_task(eval_service.process_job(job_id))
        app.state.job_tasks.add(task)
        task.add_done_callback(app.state.job_tasks.discard)

    yield

    for task in list(app.state.job_tasks):
        task.cancel()   # the job row stays 'running' and resumes on next start
    await close_soap_client()


app = FastAPI(
    title="Starr Health Claims Copilot",
    description="AI-powered health insurance claims processing platform",
    version="0.2.0",
    lifespan=lifespan,
)

def _gated(path: str) -> bool:
    return path.startswith("/api/v1") or (settings.protect_eval and path.startswith("/api/eval"))


@app.middleware("http")
async def require_access_token(request: Request, call_next):
    """Bearer-token gate for the officer API.  The static workbench, /health and the
    API schema stay public; they contain no claim data."""
    expected = settings.access_token

    if expected and _gated(request.url.path):
        scheme, _, supplied = request.headers.get("authorization", "").partition(" ")
        ok = scheme.lower() == "bearer" and hmac.compare_digest(supplied.encode(), expected.encode())
        if not ok:
            return JSONResponse(
                {"detail": "Authentication required"}, status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )

    return await call_next(request)


app.include_router(claims_router, prefix="/api/v1")
app.include_router(adjudication_router, prefix="/api/v1")
app.include_router(eval_router)


@app.get("/")
async def root():
    return {
        "message": "Starr Health Claims Copilot API",
        "status": "running",
        "workbench": "/workbench/",
    }


@app.get("/health")
async def health_check():
    return {
        "status": "healthy",
        "service": "claims-api",
        "version": "0.2.0",
    }


if FRONTEND_DIR.is_dir():
    app.mount("/workbench", StaticFiles(directory=FRONTEND_DIR, html=True), name="workbench")
