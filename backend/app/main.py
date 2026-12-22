
from fastapi import FastAPI

from app.api.claims import router as claims_router

app = FastAPI(
    title="Starr Health Claims Copilot",
    description="AI-powered health insurance claims processing platform",
    version="0.1.0",
)

app.include_router(
    claims_router,
    prefix="/api/v1",
)


@app.get("/")
async def root():
    return {
        "message": "Starr Health Claims Copilot API",
        "status": "running",
    }


@app.get("/health")
async def health_check():
    return {
        "status": "healthy",
        "service": "claims-api",
        "version": "0.1.0",
    }
