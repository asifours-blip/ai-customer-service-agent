"""FastAPI 应用入口：装配路由与统一异常处理。"""

from __future__ import annotations

import logging
import mimetypes
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api import api_router
from app.config import Settings
from app.services.errors import AppError, to_error_dict

# 前端用原生 ES modules：浏览器要求 JS MIME 类型严格正确。
# Windows 注册表可能把 .js 映射为 text/plain，这里显式固定，避免模块脚本被拒绝加载。
mimetypes.add_type("text/javascript", ".js")


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # 先校验配置再碰数据库：live 模式（NO_PAID_API=false）缺 key / base_url / JWT_SECRET 等直接启动失败
    from app.config import get_settings
    from app.services.config_status import log_startup_status

    log_startup_status(get_settings())

    # 进程启动：上一个进程崩溃/重启残留的 DRAFT/INGESTING 版本（没有存活连接持有导入锁）→ FAILED
    from app.kb.service import recover_interrupted
    from app.services import database

    recovered = recover_interrupted(database.SessionLocal)
    if recovered:
        logger.warning("重启恢复：知识库版本 %s 导入未完成，已标记 FAILED", recovered)
    yield


def create_app(settings: Settings | None = None) -> FastAPI:
    # settings 缺省时按环境构建（live 配置校验仍在 lifespan 的 get_settings 里做，导入期不改变行为）
    settings = settings if settings is not None else Settings()
    app = FastAPI(
        lifespan=lifespan,
        title="Agent + RAG 智能客服与工单自动化平台",
        version=__version__,
        description="受控 Agent · 权限隔离 · 幂等工具 · LLM 评测 · CI",
    )

    # 前后端分离：跨域只在显式配置允许源时放开；鉴权走 Bearer 头、不使用 cookie，故不开启 credentials
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    # 客户端托管是本地单进程开发的便利：分离部署时 SERVE_CLIENT=false，页面由独立客户端服务提供
    if settings.serve_client:
        client_dir = Path(settings.client_dir)
        index_file = client_dir / "index.html"
        if index_file.is_file():

            @app.get("/")
            def index() -> FileResponse:
                return FileResponse(index_file)

            app.mount("/static", StaticFiles(directory=client_dir), name="static")
        else:
            logger.warning(
                "SERVE_CLIENT=true 但客户端目录不存在（%s），跳过页面托管；分离部署请置 SERVE_CLIENT=false",
                client_dir,
            )

    @app.exception_handler(AppError)
    def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content={"detail": {**to_error_dict(exc), **exc.extra()}})

    app.include_router(api_router)
    return app


app = create_app()
