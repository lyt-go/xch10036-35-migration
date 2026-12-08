"""桥梁健康监测智能分析系统 后端服务入口。

启动：uvicorn app.main:app --host 127.0.0.1 --port 8000
健康检查：GET /api/health
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import ROUTERS
from app.store import store

app = FastAPI(title="桥梁健康监测智能分析系统", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/api/health")
def health() -> dict[str, object]:
    """健康检查：确认服务已经监听、示例数据已经就绪。"""
    return {"ok": True, "app": settings.app_name, "modules": len(store.module_names())}


@app.get("/api/overview")
def overview() -> dict[str, object]:
    """运营概览：把各业务模块的待处理量汇总成看板卡片。"""
    return store.overview()


@app.get("/api/migrations/installations")
def installation_migration_view() -> dict[str, object]:
    """迁移视图：存量部署编号 → 安装期引用。

    与旧端已办理的安装期确认并列展示；旧受理号在新视图可读、可用来办理旧应变，
    但不冒充分配给新安装期，新安装期的位移读数走它自己的确认号。
    """
    installs, unattached = store.installations()
    return {
        "items": installs,
        "total": len(installs),
        "unattached_samples": unattached,
        "note": "传感器编号仅标识设备；每轮安装以 install_code 独立期次与归属，"
                "历史采集单只认安装引用，不用当前地址反推。",
    }


# 资源路由含 /api/{module}，必须放在 health / overview 之后注册，
# 否则固定路径会被动态路径抢先匹配。
for module in ROUTERS:
    app.include_router(module.router)