"""安装身份回归测试：旧应变按旧受理号签收、新安装期独立确认与位移回执。

覆盖任务约束：
- 存量部署编号迁移成安装期，历史采集单保留原编号/日期，不按当前地址反推
- 同一传感器编号两轮安装交错时，确认请求中断重试仍只记一次
- 旧端确认在新视图可读，旧受理号可用于历史应变核定，且不冒充新安装期
- 新安装期的确认与位移读数各出各自回执
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
tmpdir = tempfile.mkdtemp(prefix="test_install_")
os.environ["WORKBENCH_DB"] = os.path.join(tmpdir, "workbench.sqlite3")

import pytest

from app.services import installation
from app.store import store


@pytest.fixture()
def fresh():
    """每个用例重置到种子状态，避免用例间互相污染。"""
    for module in store.module_names():
        store.write("DELETE FROM modules WHERE name=?", (module,))
    store.write("DELETE FROM sensor_installations")
    store.write("DELETE FROM strain_samples")
    store.write("DELETE FROM install_confirmations")
    store.write("DELETE FROM install_confirm_requests")
    store.write("DELETE FROM install_confirm_syncs")
    store.write("DELETE FROM installation_data_refs")
    store.write("DELETE FROM strain_receipts")
    store.write("DELETE FROM cross_refs")
    from app.seed import SEED_ROWS
    import json
    for name, rows in SEED_ROWS.items():
        store.write("INSERT INTO modules VALUES (?,?)",
                    (name, json.dumps(rows, ensure_ascii=False)))
    store.restore_installation_seed()
    yield


def _rows(module):
    return store.rows(module)


def _checklist(install_code):
    return [row for row in _rows("strain_data")
            if row.get("install_code") == install_code]


class TestMigrationView:
    def test_same_sensor_number_kept_as_two_installs(self, fresh):
        """S-003 旧轮在珠江南侧、新轮在黄河北支座，各自独立期次与位置。"""
        installs, unattached = store.installations()
        by_code = {row["install_code"]: row for row in installs}
        old = by_code["INS-SENS-003-01"]
        new = by_code["INS-SENS-003-02"]
        assert old["sensor_no"] == new["sensor_no"] == "SENS-003"
        assert old["install_seq"] == 1 and new["install_seq"] == 2
        assert old["install_position"] == "珠江跨海大桥南侧支座"
        assert new["install_position"] == "黄河大桥北支座"
        assert old["confirmation_no"] == "CONF-003-OLD"

    def test_history_keeps_original_number_and_date(self, fresh):
        sample = installation.find_sample("STRA-H-006")
        assert sample["legacy_sensor_no"] == "SENS-003"
        assert sample["sample_date"] == "2026-08-20"
        assert sample["install_code"] == "INS-SENS-003-01"

    def test_ambiguous_sample_stays_pending(self, fresh):
        """没有安装引用的采样仍在待核，不被当前地址并入新安装期。"""
        sample = installation.find_sample("STRA-H-008")
        assert sample["install_code"] == ""
        assert sample["binding_status"] == "待核"
        assert sample["legacy_sensor_no"] == "SENS-003"

    def test_legacy_confirmation_sync_failure_visible_on_old_view(self, fresh):
        """旧端确认同步失败留在旧安装期视图，旧端回执本身不受影响。"""
        view = installation.installation_view("INS-SENS-003-01")
        assert view["legacy_confirmation"]["confirmation_no"] == "CONF-003-OLD"
        assert view["legacy_confirmation"]["origin"] == "旧写入接口"
        assert view["sync_attempts"][0]["outcome"] == "失败"
        new_view = installation.installation_view("INS-SENS-003-02")
        assert new_view["legacy_confirmation"] is None


class TestLegacyStrainCheck:
    def test_checks_by_old_confirmation_and_issues_receipt(self, fresh):
        """校验员取旧受理号给旧应变签收，出回执，且不改新安装期归属。"""
        result = installation.check_legacy_strain(
            "INS-SENS-003-01", "STRA-H-006",
            operator="校验员甲", client_req_no="REQ-LEG-1",
        )
        assert result["ok"] is True
        assert result["receipt"]["verification_ref"] == "CONF-003-OLD"
        assert result["receipt"]["confirmation_kind"] == "旧受理号"
        assert result["receipt"]["receipt_no"] != "CONF-003-OLD"
        assert "珠江跨海大桥南侧支座" in result["receipt"]["verification"]

        row = installation.find_checklist_row("INS-SENS-003-01:STRA-H-006")
        assert row is not None and row["status"] == "已校验"
        assert installation.find_sample("STRA-H-006")["binding_status"] == "已绑定"
        new_view = installation.installation_view("INS-SENS-003-02")
        assert new_view["legacy_confirmation"] is None
        assert not _checklist("INS-SENS-003-02")

    def test_repeat_request_returns_same_receipt(self, fresh):
        first = installation.check_legacy_strain(
            "INS-SENS-003-01", "STRA-H-006", operator="甲", client_req_no="REQ-1")
        again = installation.check_legacy_strain(
            "INS-SENS-003-01", "STRA-H-006", operator="甲", client_req_no="REQ-1")
        assert first["receipt"]["receipt_no"] == again["receipt"]["receipt_no"]
        assert again["code"] == "receipt_reused"
        checkrows = [r for r in _rows("strain_data")
                     if r["记录编号"] == "INS-SENS-003-01:STRA-H-006"]
        assert len(checkrows) == 1

    def test_cross_round_check_refused(self, fresh):
        result = installation.check_legacy_strain(
            "INS-SENS-003-02", "STRA-H-006", operator="甲", client_req_no="REQ-2")
        assert result["ok"] is False
        assert result["code"] == "sample_wrong_install"

    def test_pending_sample_refused(self, fresh):
        result = installation.check_legacy_strain(
            "INS-SENS-003-01", "STRA-H-008", operator="甲", client_req_no="REQ-3")
        assert result["ok"] is False
        assert result["code"] == "sample_still_pending"

    def test_old_install_without_confirmation_cannot_check(self, fresh):
        result = installation.check_legacy_strain(
            "INS-SENS-004-01", "STRA-H-003", operator="甲", client_req_no="REQ-4")
        assert result["ok"] is False
        assert result["code"] == "install_not_confirmed"


class TestInstallConfirm:
    def test_new_round_confirm_lands_in_checklist(self, fresh):
        result = installation.confirm_installation(
            "INS-SENS-003-02", operator="乙", client_req_no="REQ-NEW-1")
        assert result["ok"] is True
        confirmation_no = result["confirmation_no"]
        assert confirmation_no.startswith("CONF-INS-SENS-003-02")
        assert confirmation_no != "CONF-003-OLD"
        rows = _checklist("INS-SENS-003-02")
        assert any(r["记录编号"] == "确认-" + confirmation_no for r in rows)
        # 旧安装期的确认号没有被覆盖
        assert store.confirm_for("INS-SENS-003-01")["confirmation_no"] == "CONF-003-OLD"

    def test_interrupted_confirm_retried_once(self, fresh):
        """同一个请求号提交中断后重试：确认号只生成一次，清单只落一行。"""
        store.write(
            "INSERT INTO install_confirm_requests (client_req_no, install_code,"
            " confirmation_no, state, received_at, updated_at, attempts, last_error,"
            " matched_evidence) VALUES (?,?,?,?,?,?,?,?,?)",
            ("REQ-INT", "INS-SENS-004-01", None, "处理中",
             store.utc_now(), store.utc_now(), 1, "提交中断", "第 1 轮"),
        )
        first = installation.retry_confirmation("REQ-INT")
        assert first["ok"] is True
        confirmation_no = first["confirmation_no"]
        second = installation.retry_confirmation("REQ-INT")
        assert second["confirmation_no"] == confirmation_no
        # 再走一遍重复提交入口也不新增
        third = installation.confirm_installation(
            "INS-SENS-004-01", operator="乙", client_req_no="REQ-INT")
        assert third["confirmation_no"] == confirmation_no
        installs, _ = store.installations()
        assert sum(1 for row in installs
                   if row["install_code"] == "INS-SENS-004-01") == 1
        assert store.confirm_for("INS-SENS-004-01")["confirmation_no"] == confirmation_no
        assert len([r for r in _rows("strain_data")
                    if r["记录编号"] == "确认-" + confirmation_no]) == 1

    def test_interleaved_rounds_each_own_confirmation(self, fresh):
        """两轮安装交错确认：各自确认号与清单行，互不覆盖。"""
        a = installation.confirm_installation(
            "INS-SENS-003-02", operator="乙", client_req_no="REQ-A")
        b = installation.confirm_installation(
            "INS-SENS-005-01", operator="丙", client_req_no="REQ-B")
        assert a["confirmation_no"] != b["confirmation_no"]
        assert store.confirm_for("INS-SENS-003-02")["confirmation_no"] == a["confirmation_no"]
        assert store.confirm_for("INS-SENS-005-01")["confirmation_no"] == b["confirmation_no"]
        assert len(_checklist("INS-SENS-003-02")) == 1
        assert len(_checklist("INS-SENS-005-01")) == 1

    def test_pending_install_cannot_confirm(self, fresh):
        result = installation.confirm_installation(
            "INS-SENS-007-01", operator="乙", client_req_no="REQ-7")
        assert result["ok"] is False
        assert result["code"] == "install_not_active"


class TestNewDisplacement:
    def test_new_round_displacement_own_receipt(self, fresh):
        """同号两轮：旧轮旧应变回执 + 新轮位移回执，两笔都实出回执。"""
        legacy = installation.check_legacy_strain(
            "INS-SENS-003-01", "STRA-H-006", operator="甲", client_req_no="REQ-LEG")
        confirmed = installation.confirm_installation(
            "INS-SENS-003-02", operator="乙", client_req_no="REQ-NEW")
        disp = installation.new_install_displacement(
            "INS-SENS-003-02", record_no="DISP-003", operator="甲",
            client_req_no="REQ-DISP",
        )
        assert legacy["ok"] and confirmed["ok"] and disp["ok"]
        assert disp["receipt"]["verification_ref"] == confirmed["confirmation_no"]
        assert disp["receipt"]["receipt_no"] != legacy["receipt"]["receipt_no"]
        assert disp["receipt"]["install_code"] == "INS-SENS-003-02"
        record = installation.find_record("DISP-003", "displacement_data")
        assert record["status"] == "已核对"
        assert record["install_code"] == "INS-SENS-003-02"
        # 旧安装期的回执仍是自己的，不被新回执覆盖
        old_view = installation.installation_view("INS-SENS-003-01")
        assert old_view["receipts"][0]["receipt_no"] == legacy["receipt"]["receipt_no"]

    def test_displacement_requires_own_confirmation(self, fresh):
        result = installation.new_install_displacement(
            "INS-SENS-003-02", record_no="DISP-003", operator="甲",
            client_req_no="REQ-DISP",
        )
        assert result["ok"] is False
        assert result["code"] == "install_not_confirmed"

    def test_retired_round_cannot_report_new_displacement(self, fresh):
        result = installation.new_install_displacement(
            "INS-SENS-003-01", record_no="DISP-001", operator="甲",
            client_req_no="REQ-OLD-DISP",
        )
        assert result["ok"] is False
        assert result["code"] == "install_not_active"


class TestAmbiguity:
    def test_date_outside_install_refused(self, fresh):
        result = installation.resolve_ambiguous_sample(
            "STRA-H-008", "INS-SENS-003-01", operator="甲", client_req_no="REQ-W")
        assert result["ok"] is False
        assert result["code"] == "date_outside_install"

    def test_overlapping_periods_still_ambiguous(self, fresh):
        """日期同时落在两轮安装期时，不因当前地址选一期。"""
        with store.connect() as db:
            db.execute(
                "UPDATE sensor_installations SET install_start='2026-09-01',"
                " install_end=NULL WHERE install_code='INS-SENS-003-01'"
            )
        result = installation.resolve_ambiguous_sample(
            "STRA-H-008", "INS-SENS-003-02", operator="甲", client_req_no="REQ-W2")
        assert result["ok"] is False
        assert result["code"] == "period_ambiguous"

    def test_unique_period_resolves_then_checks(self, fresh):
        """日期只落属于新安装期时，明确时期后可继续办理。"""
        result = installation.resolve_ambiguous_sample(
            "STRA-H-008", "INS-SENS-003-02", operator="甲", client_req_no="REQ-R")
        assert result["ok"] is True
        assert installation.find_sample("STRA-H-008")["binding_status"] == "已绑定"
        # 新安装期尚未确认，仍不能签收旧应变
        blocked = installation.check_legacy_strain(
            "INS-SENS-003-02", "STRA-H-008", operator="甲", client_req_no="REQ-R2")
        assert blocked["code"] == "install_not_confirmed"


class TestEvidence:
    def test_evidence_lists_every_matched_link(self, fresh):
        installation.check_legacy_strain(
            "INS-SENS-003-01", "STRA-H-006", operator="甲", client_req_no="REQ-E")
        data = installation.evidence("INS-SENS-003-01")
        kinds = {row["kind"] for row in data["evidence"]}
        assert "历史采集单" in kinds
        assert "安装确认" in kinds
        assert "校验回执" in kinds
        receipt_row = next(row for row in data["evidence"] if row["kind"] == "校验回执")
        assert receipt_row["receipt_no"] == "RC-REQ-E"
        assert receipt_row["verification_ref"] == "CONF-003-OLD"
        assert data["sync_attempts"], "旧同步失败也要留在证据里"

    def test_idempotent_confirm_keeps_evidence(self, fresh):
        first = installation.confirm_installation(
            "INS-SENS-003-02", operator="乙", client_req_no="REQ-EV")
        installation.confirm_installation(
            "INS-SENS-003-02", operator="乙", client_req_no="REQ-EV")
        data = installation.evidence("INS-SENS-003-02")
        requests = [row for row in data["evidence"] if row["kind"] == "确认请求"]
        assert len(requests) == 1
        assert requests[0]["confirmation_no"] == first["confirmation_no"]
