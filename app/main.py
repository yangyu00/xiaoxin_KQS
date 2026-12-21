"""应用入口：只做组装，不含业务逻辑。"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from loguru import logger

from app.api.routes import router
from app.bootstrap import AppContext
from app.core.logging import configure_logging, log_requests
from app.core.settings import Settings
from app.core.settings import settings as default_settings
from app.workflow.graph import create_workflow


def create_app(cfg: Settings | None = None) -> FastAPI:
    cfg = cfg or default_settings
    configure_logging()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        problems = cfg.validate()
        if problems:
            raise RuntimeError("启动配置不完整：\n- " + "\n- ".join(problems))

        logger.info("应用启动中…")
        ctx = AppContext(cfg)
        await ctx.startup()
        app.state.context = ctx
        app.state.workflow = create_workflow(ctx)
        logger.info("应用启动完成")
        try:
            yield
        finally:
            await ctx.aclose()
            logger.info("应用已关闭")

    app = FastAPI(
        title="智能问答系统",
        version="2.0.0",
        lifespan=lifespan,
    )
    app.middleware("http")(log_requests)
    app.include_router(router)
    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=default_settings.API_HOST,
        port=default_settings.API_PORT,
        reload=False,
        server_header=False,
    )
