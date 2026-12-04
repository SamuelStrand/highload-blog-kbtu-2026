"""Application composition; domain behavior lives in each application's package."""

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from blog_service.comments.router import router as comments_router
from blog_service.core.config import Settings
from blog_service.core.database import create_engine, get_session, session_factory
from blog_service.core.errors import register_error_handlers
from blog_service.core.model_registry import Base  # noqa: F401 -- register every domain model
from blog_service.core.schemas import ErrorResponse
from blog_service.posts.router import router as posts_router


def create_app(
    settings: Settings | None = None,
    *,
    engine: AsyncEngine | None = None,
    list_engine: AsyncEngine | None = None,
    read_cache=None,
) -> FastAPI:
    settings = settings or Settings.load()
    engine = engine or create_engine(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            if read_cache is not None:
                await read_cache.redis.aclose()
            if list_engine is not None and list_engine is not engine:
                await list_engine.dispose()
            await engine.dispose()

    app = FastAPI(
        title="SIS-2 Blog Platform",
        version="0.1.0",
        lifespan=lifespan,
        description="The same REST/JSON API served over HTTP/1.1 and HTTP/2.",
        responses={status: {"model": ErrorResponse} for status in (400, 401, 404, 409, 422, 503)},
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory(engine)
    app.state.list_session_factory = (
        session_factory(list_engine) if list_engine is not None else app.state.session_factory
    )
    register_error_handlers(app)
    if read_cache is not None:
        app.state.session_factory.configure(info={"read_cache": read_cache})
        read_cache.instrument(engine)

        @app.get("/live", include_in_schema=False)
        async def live():
            return {"status": "alive"}

        @app.get("/metrics", include_in_schema=False)
        async def metrics():
            return dict(read_cache.metrics, db_checked_out=engine.pool.checkedout())
    app.include_router(posts_router)
    app.include_router(comments_router)

    @app.get("/health", tags=["operations"])
    async def health(session: AsyncSession = Depends(get_session, scope="function")):
        database = await session.scalar(text("SELECT current_database()"))
        return {"status": "ok", "database": database}

    return app
