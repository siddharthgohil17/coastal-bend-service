from fastapi import FastAPI

app = FastAPI(
    title="Coastal Bend Member Service",
    description="Tenant-scoped member ingestion and golden record API",
    version="1.0.0",
)


@app.get("/health", tags=["Health"])
async def health():
    return {"status": "healthy"}


@app.get("/ready", tags=["Health"])
async def readiness():
    return {"status": "ready"}
