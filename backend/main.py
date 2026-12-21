from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from config import settings
from api.routes import router
from api.websocket import ws_router
from graph.redis_store import store
from db.mongo import mongo_db

app = FastAPI(
    title="AgentOS",
    description="Multi-agent task orchestration framework",
    version="0.1.0",
    debug=settings.debug,
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        settings.frontend_url.strip().rstrip("/"),
        "http://localhost:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Startup / Shutdown events
# ---------------------------------------------------------------------------

@app.on_event("startup")
async def startup():
    """Connect to Redis and MongoDB. A failure is printed, but the server keeps running."""

    # Print only the start of the Redis URL (never the password)
    url = settings.redis_url
    scheme = url.split("://")[0] if "://" in url else "NO SCHEME"
    print(f"Redis URL scheme: {scheme}")

    try:
        await store.connect()
        print("✅ Connected to Redis")
    except Exception as e:
        print(f"❌ Redis connection failed: {e}")

    # MongoDB handles its own errors inside connect()
    await mongo_db.connect()
    if getattr(mongo_db, "_client", None) is not None:
        print("✅ MongoDB connected")
    else:
        print("⚠️ MongoDB not connected (runs will not be saved to history)")


@app.on_event("shutdown")
async def shutdown():
    try:
        await store.disconnect()
    except Exception:
        pass
    try:
        await mongo_db.disconnect()
    except Exception:
        pass
    print("🔌 Disconnected")


# ---------------------------------------------------------------------------
# Root route
# ---------------------------------------------------------------------------

@app.get("/", tags=["meta"])
async def root():
    """Root endpoint: API information"""
    return {
        "service": "AgentOS Backend",
        "version": "0.1.0",
        "status": "running",
        "docs": "/docs",
        "health": "/health",
        "endpoints": {
            "submit_goal": "POST /api/goal",
            "get_run": "GET /api/runs/{run_id}",
            "get_history": "GET /api/runs/history",
            "websocket": "WS /api/ws/{run_id}",
        },
    }


# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

app.include_router(router, prefix="/api")
app.include_router(ws_router, prefix="/api")


# ---------------------------------------------------------------------------
# Health check: GET for browsers, HEAD for UptimeRobot
# Returns 503 when Redis is down
# ---------------------------------------------------------------------------

@app.api_route("/health", methods=["GET", "HEAD"], tags=["meta"])
async def health(response: Response):
    redis_ok = False
    try:
        await store.client.ping()
        redis_ok = True
    except Exception:
        pass

    if not redis_ok:
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "version": "0.1.0", "redis": False},
        )

    return {"status": "ok", "version": "0.1.0", "redis": True}


# ---------------------------------------------------------------------------
# Dev entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)