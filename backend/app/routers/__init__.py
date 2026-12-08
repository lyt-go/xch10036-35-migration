"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

# installs 必须在 resource 之前注册：resource 的 /api/{module} 会先吃掉
# /api/installs 这类两段路径。
from app.routers import installs, resource, cross_ref

ROUTERS = [installs, resource, cross_ref]
