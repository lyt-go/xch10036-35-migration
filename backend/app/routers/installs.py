"""安装身份 API：安装期视图、旧应变核定、新安装确认与位移读数。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services import installation

router = APIRouter(prefix="/api/installs", tags=["安装身份"])


class LegacyCheckPayload(BaseModel):
    sample_no: str
    operator: str = "校验员"
    client_req_no: str


class ConfirmPayload(BaseModel):
    operator: str = "部署责任人"
    client_req_no: str


class RetryPayload(BaseModel):
    client_req_no: str


class DisplacementPayload(BaseModel):
    record_no: str
    operator: str = "校验员"
    client_req_no: str


class ResolvePayload(BaseModel):
    sample_no: str
    install_code: str
    operator: str
    client_req_no: str


@router.get("")
def list_installations() -> dict[str, Any]:
    """安装期总表：一轮安装一条，含旧确认号、请求状态与待核量。"""
    return installation.list_installations()


@router.get("/unattached")
def unattached_samples() -> dict[str, Any]:
    """尚无安装引用的采集单集中列在这里，仍待核，不并入任何存疑期次。"""
    rows = installation.store.execute_read(
        "SELECT sample_no, sample_date, legacy_sensor_no, binding_status,"
        " binding_source FROM strain_samples WHERE install_code=''"
        " ORDER BY sample_date, sample_no"
    )
    keys = ("sample_no", "sample_date", "legacy_sensor_no", "binding_status",
            "binding_source")
    items = [dict(zip(keys, row)) for row in rows]
    return {"items": items, "total": len(items)}


@router.get("/{install_code}")
def installation_view(install_code: str) -> dict[str, Any]:
    """按安装期读视图：当时位置、历史采集、旧受理号、同步留痕、回执。"""
    view = installation.installation_view(install_code)
    if view is None:
        raise HTTPException(status_code=404, detail=f"安装期 {install_code} 不存在")
    return view


@router.get("/{install_code}/evidence")
def installation_evidence(install_code: str) -> dict[str, Any]:
    """已实际匹配过的安装证据逐条可核对。"""
    result = installation.evidence(install_code)
    if result is None:
        raise HTTPException(status_code=404, detail=f"安装期 {install_code} 不存在")
    return result


@router.post("/{install_code}/legacy-strain")
def legacy_strain(install_code: str, payload: LegacyCheckPayload) -> dict[str, Any]:
    """校验员从新视图取旧受理号，按当时归属办历史应变核定并出回执。"""
    return installation.check_legacy_strain(
        install_code, payload.sample_no,
        operator=payload.operator, client_req_no=payload.client_req_no,
    )


@router.post("/{install_code}/confirm")
def confirm(install_code: str, payload: ConfirmPayload) -> dict[str, Any]:
    """新一轮安装确认落到应变待校验清单；同请求号重复提交只记一次。"""
    return installation.confirm_installation(
        install_code, operator=payload.operator,
        client_req_no=payload.client_req_no,
    )


@router.post("/{install_code}/retry-confirm")
def retry(install_code: str, payload: RetryPayload) -> dict[str, Any]:
    """提交中断后的重试：沿用原请求，不新增第二次确认。"""
    result = installation.retry_confirmation(payload.client_req_no)
    if result["ok"] is False:
        raise HTTPException(status_code=404, detail=result["message"])
    return result


@router.post("/{install_code}/displacement")
def displacement(install_code: str, payload: DisplacementPayload) -> dict[str, Any]:
    """为新安装期办理自己的位移读数，回执按本轮归属。"""
    return installation.new_install_displacement(
        install_code, record_no=payload.record_no, operator=payload.operator,
        client_req_no=payload.client_req_no,
    )


@router.post("/{install_code}/resolve-sample")
def resolve_sample(install_code: str, payload: ResolvePayload) -> dict[str, Any]:
    """歧义采集单明确时期后才继续办理，按日期匹配而不是按当前地址。"""
    return installation.resolve_ambiguous_sample(
        payload.sample_no, payload.install_code,
        operator=payload.operator, client_req_no=payload.client_req_no,
    )
