"""安装身份服务：把传感器编号和「哪一轮实际安装」分开。

传感器编号是设备编号，可以随设备搬迁复用；同一编号的两轮安装是两条独立
安装期，各有期次、当时位置和归属。历史采集单只认自己的安装引用，不拿当前
地址回推；旧端已受理的确认按当时安装期保留确认号，同步失败只留在同步侧，
新视图仍读得到旧受理号，新请求也不受旧回执影响。
"""
from __future__ import annotations

from typing import Any

from app.store import store

STRAIN_MODULE = "strain_data"
DISPLACEMENT_MODULE = "displacement_data"

_SAMPLE_KEYS = ("sample_no", "sample_date", "install_code", "legacy_sensor_no",
                "binding_status", "binding_source", "binding_evidence", "verified_at")
_RECEIPT_KEYS = ("client_req_no", "receipt_no", "action", "install_code",
                 "sample_no", "verification_ref", "confirmation_kind", "sensor_no",
                 "issued_at", "issued_by", "verification")
_REQUEST_KEYS = ("client_req_no", "install_code", "confirmation_no", "state",
                 "received_at", "updated_at", "attempts", "last_error",
                 "matched_evidence")


def checklist_rows() -> list[dict[str, Any]]:
    return store.rows(STRAIN_MODULE)


def find_checklist_row(record_no: str) -> dict | None:
    return next(
        (row for row in checklist_rows() if row.get("记录编号") == record_no), None
    )


def find_record(record_no: str, module: str) -> dict | None:
    return next(
        (row for row in store.rows(module) if row.get("记录编号") == record_no), None
    )


def find_sample(sample_no: str) -> dict | None:
    rows = store.execute_read(
        "SELECT sample_no, sample_date, install_code, legacy_sensor_no,"
        " binding_status, binding_source, binding_evidence, verified_at"
        " FROM strain_samples WHERE sample_no=?",
        (sample_no,),
    )
    return dict(zip(_SAMPLE_KEYS, rows[0])) if rows else None


def install_row(install_code: str) -> dict | None:
    installs, _ = store.installations()
    return next((row for row in installs if row["install_code"] == install_code), None)


def _all_installs() -> list[dict]:
    installs, _ = store.installations()
    return installs


def receipt(client_req_no: str) -> dict | None:
    rows = store.execute_read(
        "SELECT client_req_no, receipt_no, action, install_code, sample_no,"
        " verification_ref, confirmation_kind, sensor_no, issued_at, issued_by,"
        " verification FROM strain_receipts WHERE client_req_no=?",
        (client_req_no,),
    )
    return dict(zip(_RECEIPT_KEYS, rows[0])) if rows else None


def request(client_req_no: str) -> dict | None:
    rows = store.execute_read(
        "SELECT client_req_no, install_code, confirmation_no, state,"
        " received_at, updated_at, attempts, last_error, matched_evidence"
        " FROM install_confirm_requests WHERE client_req_no=?",
        (client_req_no,),
    )
    return dict(zip(_REQUEST_KEYS, rows[0])) if rows else None


def _save_receipt(receipt_row: dict):
    store.write(
        "INSERT OR IGNORE INTO strain_receipts (client_req_no, receipt_no, action,"
        " install_code, sample_no, verification_ref, confirmation_kind, sensor_no,"
        " issued_at, issued_by, verification) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        tuple(receipt_row[key] for key in _RECEIPT_KEYS),
    )


def _receipt_answer(receipt_row: dict, *, repeated: bool) -> dict[str, Any]:
    return {
        "ok": True,
        "code": "receipt_reused" if repeated else "receipt_issued",
        "message": (
            f"请求 {receipt_row['client_req_no']} 已办过，沿用回执 {receipt_row['receipt_no']}"
            if repeated else
            f"已按安装期 {receipt_row['install_code']} 出具{receipt_row['action']}回执"
            f" {receipt_row['receipt_no']}（核验依据 {receipt_row['verification_ref']}）"
        ),
        "receipt": receipt_row,
        "receipt_no": receipt_row["receipt_no"],
        "verification_ref": receipt_row["verification_ref"],
    }


def _sample_active_in(install: dict, sample_date: str) -> bool:
    """只看安装期自己的起止；绝不拿传感器档案的当前地址来对齐日期。"""
    if not sample_date:
        return False
    start = install.get("install_start") or ""
    end = install.get("install_end") or ""
    if start and sample_date < start:
        return False
    if end and sample_date > end:
        return False
    return True


def list_installations() -> dict[str, Any]:
    installs, unattached = store.installations()
    return {"items": installs, "total": len(installs), "unattached_samples": unattached}


def installation_view(install_code: str) -> dict | None:
    return store.install_view(install_code)


def _evidence_links(install: dict, sample_no: str, record_id: int):
    """把实际匹配过的证据挂到清单行的关联面板，供事后逐条核对。"""
    sensor_id = install.get("sensor_id")
    if not sensor_id:
        return
    store.add_cross_ref(
        STRAIN_MODULE, record_id, "sensor_deploy", int(sensor_id),
        f"sample_evidence:{sample_no}",
    )
    store.add_cross_ref(
        STRAIN_MODULE, record_id, "sensor_deploy", int(sensor_id),
        f"install_evidence:{install['install_code']}",
    )


def _ensure_legacy_checklist_row(install: dict, sample: dict) -> tuple[dict, bool]:
    """历史采集单在待校验清单里的行按安装期引用命名，缺了就补一条待校验。"""
    record_no = f"{install['install_code']}:{sample['sample_no']}"
    existing = find_checklist_row(record_no)
    if existing is not None:
        return existing, False
    with store.edit(STRAIN_MODULE):
        rows = store.rows(STRAIN_MODULE)
        record = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "记录编号": record_no,
            "传感器编号": sample["legacy_sensor_no"] or install["sensor_no"],
            "应变值": "历史采集原值",
            "温度补偿": "按当时采集单",
            "采集时间": sample["sample_date"],
            "数据来源": "历史采集单迁移",
            "记录人": "迁移任务",
            "备注说明": f"{install['install_position']} · 安装期 {install['install_code']}",
            "install_code": install["install_code"],
            "status": "待校验",
            "pending": True,
            "abnormal": False,
        }
        rows.append(record)
    return record, True


def check_legacy_strain(install_code: str, sample_no: str, *, operator: str,
                        client_req_no: str) -> dict[str, Any]:
    """旧应变核定：读旧受理号、按当时安装期归属签收，出一张独立回执。"""
    done = receipt(client_req_no)
    if done:
        return _receipt_answer(done, repeated=True)
    if not client_req_no.strip():
        return {"ok": False, "code": "request_no_required",
                "message": "办理旧应变核定必须带请求号，否则无法保证只记一次"}

    install = install_row(install_code)
    if install is None:
        return {"ok": False, "code": "install_not_found",
                "message": f"安装期 {install_code} 不存在"}
    sample = find_sample(sample_no)
    if sample is None:
        return {"ok": False, "code": "sample_not_found",
                "message": f"历史采集单 {sample_no} 不存在"}
    if sample["binding_status"] != "已绑定" or not sample["install_code"]:
        return {"ok": False, "code": "sample_still_pending",
                "message": f"采集单 {sample_no} 仍在待核，时期未确认前不能校验；"
                           "先明确安装期再继续办理"}
    if sample["install_code"] != install_code:
        return {"ok": False, "code": "sample_wrong_install",
                "message": f"采集单 {sample_no} 的安装引用是 {sample['install_code']}，"
                           f"不属于安装期 {install_code}"}

    confirmation = store.confirm_for(install_code)
    if confirmation is None:
        return {"ok": False, "code": "install_not_confirmed",
                "message": f"安装期 {install_code} 还没有已受理的安装确认，"
                           "旧应变不能按当时归属签收"}

    record, created = _ensure_legacy_checklist_row(install, sample)
    if record.get("status") == "已校验" and not created:
        return {
            "ok": False, "code": "already_verified",
            "message": f"采集单 {sample_no} 已按安装期 {install_code} 校验过，"
                       "不重复签收；如需重办请换新请求号并先重置校验",
        }

    with store.edit(STRAIN_MODULE):
        # 重新取本次事务快照里的行，不能改上一次读到的副本。
        record = find_checklist_row(f"{install_code}:{sample_no}")
        if record is None:
            return {"ok": False, "code": "checklist_row_missing",
                    "message": "校验清单行在写入事务中不见了"}
        record["status"] = "已校验"
        record["pending"] = False
        record["install_code"] = install_code
        receipt_row = {
            "client_req_no": client_req_no,
            "receipt_no": f"RC-{client_req_no}",
            "action": "历史应变核定",
            "install_code": install_code,
            "sample_no": sample_no,
            "verification_ref": confirmation["confirmation_no"],
            "confirmation_kind": "旧受理号",
            "sensor_no": confirmation["sensor_no"],
            "issued_at": store.utc_now(),
            "issued_by": operator,
            "verification": (
                f"按安装期 {install_code}（第 {install['install_seq']} 轮，"
                f"{install['install_position']}）当时归属签收；采集单 {sample_no} "
                f"保留 {sample['sample_date']} 原采集日期"
            ),
        }
        _save_receipt(receipt_row)
        store.write(
            "UPDATE strain_samples SET verified_at=? WHERE sample_no=?",
            (receipt_row["issued_at"], sample_no),
        )
        store.write(
            "INSERT OR IGNORE INTO installation_data_refs (install_code, module,"
            " record_no, ref_type, evidence, bound_at) VALUES (?,?,?,?,?,?)",
            (install_code, STRAIN_MODULE, sample_no, "历史应变核定",
             receipt_row["verification"], receipt_row["issued_at"]),
        )
        _evidence_links(install, sample_no, int(record["id"]))

    return _receipt_answer(receipt_row, repeated=False)


def _append_checklist_row(install: dict, confirmation_no: str, evidence: str,
                          now: str) -> dict:
    rows = store.rows(STRAIN_MODULE)
    record = {
        "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
        "记录编号": "确认-" + confirmation_no,
        "传感器编号": install["sensor_no"],
        "应变值": "—",
        "温度补偿": "—",
        "采集时间": now,
        "数据来源": "新安装期确认",
        "记录人": "部署责任人",
        "备注说明": evidence,
        "install_code": install["install_code"],
        "status": "待校验",
        "pending": True,
        "abnormal": False,
    }
    rows.append(record)
    return record


def confirm_installation(install_code: str, *, operator: str,
                         client_req_no: str) -> dict[str, Any]:
    """新一轮安装的确认结果落到应变待校验清单；同请求号只落一次。"""
    if not client_req_no.strip():
        return {"ok": False, "code": "request_no_required",
                "message": "确认安装必须带请求号，才能保证中断重试不重复登记"}
    existing = request(client_req_no)
    if existing:
        if existing["state"] == "已入清单":
            return {
                "ok": True, "code": "request_reused",
                "message": f"请求 {client_req_no} 已入清单，沿用确认号 "
                           f"{existing['confirmation_no']}",
                "confirmation_no": existing["confirmation_no"],
                "request": existing,
            }
        return retry_confirmation(client_req_no)

    install = install_row(install_code)
    if install is None:
        return {"ok": False, "code": "install_not_found",
                "message": f"安装期 {install_code} 不存在，不能确认为新安装期"}
    if install.get("status") != "运行中":
        return {"ok": False, "code": "install_not_active",
                "message": f"安装期 {install_code} 当前为 {install.get('status')}，"
                           "不能确认为本轮安装"}
    legacy = store.confirm_for(install_code)
    if legacy:
        return {
            "ok": True, "code": "already_confirmed",
            "message": f"安装期 {install_code} 已有确认 {legacy['confirmation_no']}，"
                       "沿用原确认号，不重复登记",
            "confirmation_no": legacy["confirmation_no"],
        }

    now = store.utc_now()
    seq = install["install_seq"]
    confirmation_no = f"CONF-{install_code}-{seq:02d}-{client_req_no}"
    evidence = (
        f"安装期 {install_code} 第 {seq} 轮，位置 {install['install_position']}，"
        f"起始 {install.get('install_start') or '未定'}，按本轮归属确认"
    )
    # 先落请求状态，再写清单与确认号：中途中断后重试读得到同一请求。
    store.write(
        "INSERT OR IGNORE INTO install_confirm_requests (client_req_no, install_code,"
        " confirmation_no, state, received_at, updated_at, attempts, last_error,"
        " matched_evidence) VALUES (?,?,?,?,?,?,?,?,?)",
        (client_req_no, install_code, None, "处理中", now, now, 1, None, evidence),
    )
    with store.edit(STRAIN_MODULE):
        _append_checklist_row(install, confirmation_no, evidence, now)
        store.write(
            "INSERT OR IGNORE INTO install_confirmations (confirmation_no,"
            " install_code, sensor_no, confirmed_at, confirmed_by, origin,"
            " client_req_no, match_evidence, synced_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (confirmation_no, install_code, install["sensor_no"], now, operator,
             "新安装期确认", client_req_no, evidence, now),
        )
        store.write(
            "INSERT OR IGNORE INTO installation_data_refs (install_code, module,"
            " record_no, ref_type, evidence, bound_at) VALUES (?,?,?,?,?,?)",
            (install_code, STRAIN_MODULE, "确认-" + confirmation_no,
             "新安装确认", evidence, now),
        )
        store.write(
            "UPDATE install_confirm_requests SET confirmation_no=?, state='已入清单',"
            " updated_at=? WHERE client_req_no=?",
            (confirmation_no, now, client_req_no),
        )
    return {
        "ok": True, "code": "confirmed",
        "message": f"安装期 {install_code} 已确认，确认号 {confirmation_no}，"
                   "已落入应变待校验清单",
        "confirmation_no": confirmation_no,
    }


def retry_confirmation(client_req_no: str) -> dict[str, Any]:
    """提交中断后的重试：沿用原请求，不再补第二张确认号。"""
    existing = request(client_req_no)
    if existing is None:
        return {"ok": False, "code": "request_not_found",
                "message": f"请求 {client_req_no} 未受理，不能重试"}
    if existing["state"] == "已入清单":
        return {
            "ok": True, "code": "request_reused",
            "message": f"请求 {client_req_no} 已完成，沿用确认号 {existing['confirmation_no']}",
            "confirmation_no": existing["confirmation_no"],
            "request": existing,
        }
    install = install_row(existing["install_code"])
    if install is None:
        return {"ok": False, "code": "install_not_found",
                "message": f"安装期 {existing['install_code']} 不存在"}
    now = store.utc_now()
    # 中断时确认号和清单行可能都已落库，重试只补齐缺失的一侧。
    confirmed = store.execute_read(
        "SELECT confirmation_no FROM install_confirmations WHERE install_code=?",
        (existing["install_code"],),
    )
    confirmation_no = (
        confirmed[0][0] if confirmed else existing["confirmation_no"]
    )
    if not confirmation_no:
        confirmation_no = (
            f"CONF-{existing['install_code']}-"
            f"{install['install_seq']:02d}-{client_req_no}"
        )
    with store.edit(STRAIN_MODULE):
        if not find_checklist_row("确认-" + confirmation_no):
            _append_checklist_row(install, confirmation_no,
                                  existing["matched_evidence"] or "重试沿用原匹配证据", now)
        store.write(
            "INSERT OR IGNORE INTO install_confirmations (confirmation_no,"
            " install_code, sensor_no, confirmed_at, confirmed_by, origin,"
            " client_req_no, match_evidence, synced_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (confirmation_no, existing["install_code"], install["sensor_no"], now,
             "重试补记", "新安装期确认", client_req_no,
             existing["matched_evidence"] or "重试沿用原匹配证据", now),
        )
        store.write(
            "UPDATE install_confirm_requests SET confirmation_no=?, state='已入清单',"
            " updated_at=?, attempts=attempts+1, last_error=NULL WHERE client_req_no=?",
            (confirmation_no, now, client_req_no),
        )
    return {
        "ok": True, "code": "request_reused",
        "message": f"请求 {client_req_no} 中断后重试，仍只记一次，"
                   f"确认号 {confirmation_no}",
        "confirmation_no": confirmation_no,
    }


def new_install_displacement(install_code: str, *, record_no: str, operator: str,
                             client_req_no: str) -> dict[str, Any]:
    """为新安装期办理本轮位移读数：独立回执，不借用旧安装期的历史回执。"""
    done = receipt(client_req_no)
    if done:
        return _receipt_answer(done, repeated=True)
    if not client_req_no.strip():
        return {"ok": False, "code": "request_no_required",
                "message": "办理位移读数必须带请求号，才能保证只记一次"}

    install = install_row(install_code)
    if install is None:
        return {"ok": False, "code": "install_not_found",
                "message": f"安装期 {install_code} 不存在"}
    if install.get("status") != "运行中" or install.get("install_end"):
        return {"ok": False, "code": "install_not_active",
                "message": f"安装期 {install_code} 当前为 {install.get('status')}，"
                           "不是当前在装期次，不能办理本轮位移读数"}
    confirmation = store.confirm_for(install_code)
    if confirmation is None:
        return {"ok": False, "code": "install_not_confirmed",
                "message": f"安装期 {install_code} 还没有本轮安装确认，"
                           "位移读数没有归属依据"}

    record = find_record(record_no, DISPLACEMENT_MODULE)
    if record is None:
        return {"ok": False, "code": "reading_not_found",
                "message": f"位移记录 {record_no} 不存在"}
    if record.get("传感器编号") != install["sensor_no"]:
        return {
            "ok": False, "code": "reading_wrong_sensor",
            "message": f"位移记录 {record_no} 的传感器编号是 "
                       f"{record.get('传感器编号')}，不属于安装期 {install_code}",
        }
    if record.get("status") == "已核对":
        return {"ok": False, "code": "reading_already_checked",
                "message": f"位移记录 {record_no} 已核对，不重复登记"}

    now = store.utc_now()
    receipt_row = {
        "client_req_no": client_req_no,
        "receipt_no": f"RC-{client_req_no}",
        "action": "新安装期位移读数",
        "install_code": install_code,
        "sample_no": record_no,
        "verification_ref": confirmation["confirmation_no"],
        "confirmation_kind": "新安装期确认号",
        "sensor_no": install["sensor_no"],
        "issued_at": now,
        "issued_by": operator,
        "verification": (
            f"安装期 {install_code} 第 {install['install_seq']} 轮"
            f"（{install['install_position']}）归属；记录 {record_no} "
            "按本轮读数核对"
        ),
    }
    with store.edit(DISPLACEMENT_MODULE):
        # 事务快照里重新定位记录，避免改动事务外读到的副本。
        record = find_record(record_no, DISPLACEMENT_MODULE)
        if record is None:
            return {"ok": False, "code": "reading_not_found",
                    "message": f"位移记录 {record_no} 在写入事务中不见了"}
        record["status"] = "已核对"
        record["pending"] = False
        record["install_code"] = install_code
        _save_receipt(receipt_row)
        store.write(
            "INSERT OR IGNORE INTO installation_data_refs (install_code, module,"
            " record_no, ref_type, evidence, bound_at) VALUES (?,?,?,?,?,?)",
            (install_code, DISPLACEMENT_MODULE, record_no, "新安装期位移",
             receipt_row["verification"], now),
        )
        if install.get("sensor_id"):
            store.add_cross_ref(
                DISPLACEMENT_MODULE, int(record["id"]), "sensor_deploy",
                int(install["sensor_id"]),
                f"install_evidence:{install_code}",
            )
    return {
        "ok": True, "code": "receipt_issued",
        "message": f"已为新安装期 {install_code} 出具位移读数回执 "
                   f"{receipt_row['receipt_no']}（核验依据 {confirmation['confirmation_no']}）",
        "receipt": receipt_row,
        "receipt_no": receipt_row["receipt_no"],
        "verification_ref": confirmation["confirmation_no"],
    }


def resolve_ambiguous_sample(sample_no: str, install_code: str, *, operator: str,
                             client_req_no: str) -> dict[str, Any]:
    """待核采集单明确时期之后才继续办理：按日期与安装期匹配，写回安装引用。"""
    sample = find_sample(sample_no)
    if sample is None:
        return {"ok": False, "code": "sample_not_found",
                "message": f"采集单 {sample_no} 不存在"}
    if sample["binding_status"] != "待核":
        return {"ok": False, "code": "sample_already_bound",
                "message": f"采集单 {sample_no} 已绑定安装期 {sample['install_code']}，"
                           "不重复改判"}
    install = install_row(install_code)
    if install is None:
        return {"ok": False, "code": "install_not_found",
                "message": f"安装期 {install_code} 不存在"}
    if not _sample_active_in(install, sample["sample_date"]):
        return {
            "ok": False, "code": "date_outside_install",
            "message": f"采集日期 {sample['sample_date']} 不在安装期 {install_code} "
                       f"（{install.get('install_start') or '未定'}~"
                       f"{install.get('install_end') or '在装'}）内，"
                       "不能拿当前地址或编号硬并进去",
        }
    # 编号只能说明是哪台设备；日期只落在某一期才算时期明确，两期都覆盖仍算歧义。
    covering = [
        other for other in _all_installs()
        if other["sensor_no"] == sample["legacy_sensor_no"]
        and _sample_active_in(other, sample["sample_date"])
    ]
    if len(covering) != 1 or covering[0]["install_code"] != install_code:
        return {
            "ok": False, "code": "period_ambiguous",
            "message": f"采集日期 {sample['sample_date']} 同时落在 "
                       f"{'、'.join(other['install_code'] for other in covering) or '无安装期'}，"
                       "时期仍不唯一，不能靠当前地址选一期",
        }
    if sample["legacy_sensor_no"] != install["sensor_no"]:
        return {
            "ok": False, "code": "sensor_mismatch",
            "message": f"采集单原编号 {sample['legacy_sensor_no']} 与安装期编号 "
                       f"{install['sensor_no']} 不一致",
        }
    evidence = (
        f"处置人 {operator} 按采集日期 {sample['sample_date']} 与安装期 {install_code}"
        f"（{install.get('install_start') or '未定'}~{install.get('install_end') or '在装'}）"
        f" 的时期匹配确认，保留原编号 {sample['legacy_sensor_no']}，未用当前地址反推；"
        f"请求号 {client_req_no}"
    )
    store.write(
        "UPDATE strain_samples SET install_code=?, binding_status='已绑定',"
        " binding_source='待核转已绑定', binding_evidence=? WHERE sample_no=?",
        (install_code, evidence, sample_no),
    )
    store.write(
        "INSERT OR IGNORE INTO installation_data_refs (install_code, module,"
        " record_no, ref_type, evidence, bound_at) VALUES (?,?,?,?,?,?)",
        (install_code, STRAIN_MODULE, sample_no, "待核转已绑定", evidence,
         store.utc_now()),
    )
    return {
        "ok": True, "code": "resolved",
        "message": f"采集单 {sample_no} 已按时期匹配归入安装期 {install_code}，"
                   "可进入该期待校验清单",
        "install_code": install_code,
        "evidence": evidence,
        "client_req_no": client_req_no,
    }


def evidence(install_code: str) -> dict[str, Any] | None:
    """已实际匹配过的安装证据全量清单，供核对；不含任何当前地址推断。"""
    view = store.install_view(install_code)
    if view is None:
        return None
    rows = []
    for sample in view["samples"]:
        rows.append({
            "kind": "历史采集单",
            "sample_no": sample["sample_no"],
            "sample_date": sample["sample_date"],
            "binding_source": sample["binding_source"],
            "evidence": sample.get("binding_evidence"),
            "verified_at": sample.get("verified_at"),
        })
    confirmation = view["legacy_confirmation"]
    if confirmation:
        rows.append({
            "kind": "安装确认",
            "confirmation_no": confirmation["confirmation_no"],
            "confirmed_at": confirmation["confirmed_at"],
            "confirmation_kind": (
                "旧受理号" if confirmation["origin"] == "旧写入接口"
                else "新安装期确认号"
            ),
            "evidence": confirmation["match_evidence"],
            "verified_at": confirmation["synced_at"],
        })
    for item in view["confirm_requests"]:
        rows.append({
            "kind": "确认请求",
            "request_no": item["client_req_no"],
            "state": item["state"],
            "confirmation_no": item["confirmation_no"],
            "evidence": item["matched_evidence"],
            "verified_at": item["updated_at"],
        })
    for ref in view["data_refs"]:
        if ref["ref_type"] in ("历史采集单", "新安装确认"):
            continue
        rows.append({
            "kind": ref["ref_type"],
            "record_no": ref["record_no"],
            "evidence": ref["evidence"],
            "verified_at": ref["bound_at"],
        })
    for item in view["receipts"]:
        rows.append({
            "kind": "校验回执",
            "request_no": item["client_req_no"],
            "receipt_no": item["receipt_no"],
            "action": item["action"],
            "verification_ref": item["verification_ref"],
            "evidence": item["verification"],
            "verified_at": item["issued_at"],
        })
    return {
        "install_code": install_code,
        "install_position": view["install_position"],
        "install_seq": view["install_seq"],
        "confirmation_no": confirmation["confirmation_no"] if confirmation else None,
        "sync_attempts": view["sync_attempts"],
        "evidence": rows,
        "count": len(rows),
    }
