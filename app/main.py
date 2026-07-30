"""FastAPI app factory with lifespan-managed DB init and LLM client."""
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.database import SessionLocal, init_db
from app.routers import auth, chat, personas, voice
from app.services.llm_client import build_llm_client

logging.basicConfig(level=logging.INFO)

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    await init_db()
    app.state.llm_client = build_llm_client(settings)
    app.state.session_factory = SessionLocal
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, lifespan=lifespan)

    # Auth first: every router below it requires a token minted by this one.
    app.include_router(auth.router)
    app.include_router(personas.router)
    app.include_router(chat.router)
    app.include_router(voice.router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        """The single-page client.

        Unauthenticated by necessity — it is the page that renders the login
        form. It ships no data of its own; everything it displays comes from the
        protected API, so an anonymous visitor gets an empty shell and a form.
        """
        return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()
