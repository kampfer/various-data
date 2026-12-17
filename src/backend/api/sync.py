"""通用数据库同步 HTTP 通道。

协议与具体库无关，注册即可同步。四个端点：
``GET /api/sync/dbs`` / ``{db}/manifest`` / ``{db}/snapshot`` / ``{db}/delta``。
每请求独立数据库连接，无共享连接状态；库缺失返回 503 显式错误。
"""

from __future__ import annotations

import logging
import sqlite3

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from sync.registry import SyncPlan, SyncRegistry

logger = logging.getLogger(__name__)


def create_sync_router(registry: SyncRegistry) -> APIRouter:
    """创建同步路由；registry 即「可同步边界」。"""

    router = APIRouter(prefix="/api/sync", tags=["sync"])

    def find_plan(db: str) -> SyncPlan:
        plan = registry.get(db)
        if plan is None:
            raise HTTPException(status_code=404, detail=f"未注册的同步库: {db}")
        return plan

    @router.get("/dbs")
    def dbs() -> dict:
        return {
            "dbs": [
                {"name": plan.name, "schema_version": plan.schema_version}
                for plan in registry.values()
            ]
        }

    @router.get("/{db}/manifest")
    def manifest(db: str) -> dict:
        plan = find_plan(db)
        try:
            return plan.manifest()
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=503, detail=f"同步库 {db} 不可用: {exc}"
            ) from exc
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(
                status_code=503, detail=f"同步库 {db} 读取失败: {exc}"
            ) from exc

    @router.get("/{db}/delta")
    def delta(db: str, request: Request) -> dict:
        plan = find_plan(db)
        watermarks = dict(request.query_params)
        try:
            return plan.delta(watermarks)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=503, detail=f"同步库 {db} 不可用: {exc}"
            ) from exc
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(
                status_code=503, detail=f"同步库 {db} 读取失败: {exc}"
            ) from exc

    @router.get("/{db}/snapshot")
    def snapshot(db: str) -> FileResponse:
        plan = find_plan(db)
        try:
            tmp = plan.snapshot()
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=503, detail=f"同步库 {db} 不可用: {exc}"
            ) from exc
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(
                status_code=503, detail=f"同步库 {db} 快照失败: {exc}"
            ) from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=500, detail=f"同步库 {db} 快照完整性检查失败: {exc}"
            ) from exc
        return FileResponse(
            tmp,
            media_type="application/octet-stream",
            filename=f"{db}.db",
            background=BackgroundTask(tmp.unlink, missing_ok=True),
        )

    return router
