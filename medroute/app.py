from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .auth import router as auth_router
from .db import make_engine, make_session_factory
from .settings import Settings

def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = make_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(app):
        yield
        engine.dispose()

    app = FastAPI(title=f"MedRoute · МИС {settings.mis}", docs_url=None,
                  redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessions = make_session_factory(engine)

    app.include_router(auth_router)

    @app.exception_handler(RequestValidationError)
    def invalid_input(request: Request, exc: RequestValidationError):
        # Никогда не возвращать входное тело, логин, пароль или токен.
        return JSONResponse({"detail": "Некорректные данные запроса"}, status_code=400)

    @app.get("/healthz", include_in_schema=False)
    def health():
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except SQLAlchemyError:
            return JSONResponse({"ok": False}, status_code=503)
        return {"ok": True, "mis": settings.mis}

    return app
