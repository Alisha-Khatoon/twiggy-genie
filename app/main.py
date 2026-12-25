"""One web service: REST API at /api, MCP server at /mcp, Genie web app at /."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import simulator
from .api import router
from .errors import TwiggyError
from .mcp_server import mcp, mcp_app
from .seed import seed

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    seed()
    task = asyncio.create_task(simulator.run())
    async with mcp.session_manager.run():
        yield
    task.cancel()


app = FastAPI(title="Twiggy Genie", lifespan=lifespan)
app.include_router(router)


@app.exception_handler(TwiggyError)
async def twiggy_error(_, e: TwiggyError):
    return JSONResponse({"error": {"code": e.code, "message": e.message}}, status_code=e.status)


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.mount("/", mcp_app)   # last: serves /mcp
