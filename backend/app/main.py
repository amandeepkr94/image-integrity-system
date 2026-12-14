import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles

from app.cache import is_redis_active
from app.config import CORS_ORIGINS, REPORT_TTL_HOURS, REQUIRE_AUTH, STATIC_DIR
from app.database import init_db
from app.routers import admin, analyze, auth, device, history, techniques
from app.security import ensure_bootstrap_admin
from app.services.lifecycle import reaper_loop

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s %(name)s  %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # --- startup ---
    init_db()
    ensure_bootstrap_admin()
    logger.info(
        "IIADS starting - auth %s, Redis %s, report TTL %.4gh",
        "required" if REQUIRE_AUTH else "DISABLED (local mode)",
        "connected" if is_redis_active() else "not configured (database fallback)",
        REPORT_TTL_HOURS,
    )
    reaper = asyncio.create_task(reaper_loop())

    yield

    # --- shutdown ---
    reaper.cancel()
    try:
        await reaper
    except asyncio.CancelledError:
        pass


app = FastAPI(
    title="Image Integrity & Authenticity Detection System",
    description=(
        "A multi-layer image forensics platform: metadata intelligence, geolocation, integrity "
        "analysis, manipulation detection, OCR and enhancement across 13 numbered modules plus "
        "the separate 04A metadata-consistency check, combined into "
        "one risk-based report. No single module output is ever presented as proof of "
        "authenticity or forgery."
    ),
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,  # required: the session cookie rides on these requests
    allow_methods=["*"],
    allow_headers=["*"],
)



class ApiGZipMiddleware(GZipMiddleware):
    """A case report is a large, highly repetitive JSON document (OCR word
    boxes, spec tables, per-module disclaimers) that compresses 5-10x.
    Starlette's GZipMiddleware would also re-compress every JPEG/PNG served
    from /static - pure CPU cost for zero gain - so it is applied to the API
    paths only."""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path", "").startswith("/static/"):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


app.add_middleware(ApiGZipMiddleware, minimum_size=1024)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

app.include_router(auth.router)
app.include_router(analyze.router)
app.include_router(history.router)
app.include_router(device.router)
app.include_router(techniques.router)
app.include_router(admin.router)


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "service": "image-integrity-detection-system",
        "version": "2.0.0",
        "modules": 13,
        "redis": is_redis_active(),
    }


@app.get("/")
def root():
    return {
        "message": "Image Integrity & Authenticity Detection System API",
        "docs": "/docs",
        "health": "/api/health",
    }
