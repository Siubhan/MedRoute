from contextlib import asynccontextmanager
import asyncio
from uuid import UUID, uuid4
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import __version__
from .auth import IntegrationAccessError, router as auth_router
from .api_common import ApiError, correlation, problem_response
from .integration import router as integration_router
from .local import router as local_router
from .management import router as management_router
from .limits import RequestLimits
from .db import make_engine, make_session_factory
from .settings import Settings

def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = make_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(app):
        worker=None
        if settings.enable_worker:
            from .worker import start_worker
            worker=start_worker(app)
        try:
            yield
        finally:
            if worker:
                stop,thread=worker
                stop.set()
                await asyncio.to_thread(thread.join,10)
            engine.dispose()

    app = FastAPI(title=f"MedRoute · МИС {settings.mis}", version=__version__, docs_url=None,
                  redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessions = make_session_factory(engine)

    app.include_router(auth_router)
    app.include_router(integration_router)
    app.include_router(local_router)
    app.include_router(management_router)

    web=Path(__file__).with_name("web")
    app.mount("/assets",StaticFiles(directory=web),name="assets")

    @app.get("/",include_in_schema=False)
    def homepage():
        return FileResponse(web/"index.html",headers={"Cache-Control":"no-store"})

    @app.middleware("http")
    async def correlation_header(request, call_next):
        if request.url.path.startswith("/v1/"):
            try:
                raw = request.headers.get("X-Correlation-ID")
                request.state.correlation_id = UUID(raw) if raw else uuid4()
            except ValueError:
                return problem_response("INVALID_REQUEST",uuid4())
        response = await call_next(request)
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["Referrer-Policy"]="no-referrer"
        response.headers["Content-Security-Policy"]="default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        if request.url.path.startswith("/local"):
            response.headers["Cache-Control"]="no-store"
        if request.url.path.startswith("/v1/"):
            response.headers["X-Correlation-ID"] = str(correlation(request))
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ApiError)
    @app.exception_handler(IntegrationAccessError)
    def domain_error(request: Request, exc):
        return problem_response(exc.code,correlation(request))

    @app.exception_handler(SQLAlchemyError)
    def db_error(request: Request, exc):
        if request.url.path.startswith("/v1/"):
            return problem_response("TEMPORARILY_UNAVAILABLE",correlation(request))
        return JSONResponse({"detail":"МИС временно недоступна"},status_code=503)


    @app.exception_handler(RequestValidationError)
    def invalid_input(request: Request, exc: RequestValidationError):
        # Никогда не возвращать входное тело, логин, пароль или токен.
        if request.url.path.startswith("/v1/"):
            return problem_response("INVALID_REQUEST",correlation(request))
        return JSONResponse({"detail": "Некорректные данные запроса"}, status_code=400)

    app.add_middleware(RequestLimits)

    @app.get("/healthz", include_in_schema=False)
    def health():
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except SQLAlchemyError:
            return JSONResponse({"ok": False}, status_code=503)
        return {"ok": True, "mis": settings.mis}

    return app
