"""Durable module records; a write transaction holds its snapshot through validation.

安装身份（与历史采集/确认）也落在这里：一轮安装对应一条安装期，历史采集
单通过「安装引用」挂到具体安装期，不再靠传感器编号 + 当前地址反推。
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS

INSTALL_CONFIRMATION_KEYS = (
    "confirmation_no", "install_code", "sensor_no", "confirmed_at",
    "confirmed_by", "origin", "client_req_no", "match_evidence", "synced_at",
)
CONFIRM_REQUEST_KEYS = (
    "client_req_no", "install_code", "confirmation_no", "state",
    "received_at", "updated_at", "attempts", "last_error", "matched_evidence",
)
INSTALLATION_KEYS = (
    "install_code", "sensor_no", "install_seq", "install_position",
    "install_start", "install_end", "sensor_id", "status", "binding_status",
    "binding_source", "migrated_at", "migrated_by",
)
STRAIN_SAMPLE_KEYS = (
    "sample_no", "sample_date", "install_code", "legacy_sensor_no",
    "binding_status", "binding_source", "binding_evidence", "verified_at",
)
STRAIN_RECEIPT_KEYS = (
    "client_req_no", "receipt_no", "action", "install_code", "sample_no",
    "verification_ref", "confirmation_kind", "sensor_no", "issued_at", "issued_by",
    "verification",
)


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS cross_refs ("
                "  source_module TEXT NOT NULL, source_id INTEGER NOT NULL,"
                "  target_module TEXT NOT NULL, target_id INTEGER NOT NULL,"
                "  ref_type TEXT NOT NULL,"
                "  PRIMARY KEY (source_module, source_id, target_module, target_id, ref_type)"
                ")"
            )
            # 一轮安装 = 一条安装期记录。编号是设备编号，可复用；位置是当轮位置，
            # 不跟随传感器档案的当前地址。
            db.execute(
                "CREATE TABLE IF NOT EXISTS sensor_installations ("
                "  install_code TEXT PRIMARY KEY, sensor_no TEXT NOT NULL,"
                "  install_seq INTEGER NOT NULL, install_position TEXT NOT NULL,"
                "  install_start TEXT, install_end TEXT,"
                "  sensor_id INTEGER, status TEXT NOT NULL,"
                "  binding_status TEXT NOT NULL, binding_source TEXT NOT NULL,"
                "  migrated_at TEXT, migrated_by TEXT"
                ")"
            )
            # 历史采集单只有拿到安装引用才进入该安装期的校验清单。
            db.execute(
                "CREATE TABLE IF NOT EXISTS strain_samples ("
                "  sample_no TEXT PRIMARY KEY, sample_date TEXT,"
                "  install_code TEXT NOT NULL DEFAULT '', legacy_sensor_no TEXT,"
                "  binding_status TEXT NOT NULL, binding_source TEXT NOT NULL,"
                "  binding_evidence TEXT, verified_at TEXT,"
                "  created_at TEXT NOT NULL"
                ")"
            )
            # 监测行到安装期的安装引用：新采集也走这张表，不再只挂传感器编号。
            db.execute(
                "CREATE TABLE IF NOT EXISTS installation_data_refs ("
                "  install_code TEXT NOT NULL, module TEXT NOT NULL,"
                "  record_no TEXT NOT NULL, ref_type TEXT NOT NULL,"
                "  evidence TEXT NOT NULL, bound_at TEXT NOT NULL,"
                "  PRIMARY KEY (install_code, module, record_no)"
                ")"
            )
            # 旧端已受理的确认（确认号）与新请求分开保管，新请求失败不影响旧回执。
            db.execute(
                "CREATE TABLE IF NOT EXISTS install_confirmations ("
                "  confirmation_no TEXT PRIMARY KEY, install_code TEXT NOT NULL,"
                "  sensor_no TEXT NOT NULL, confirmed_at TEXT NOT NULL,"
                "  confirmed_by TEXT, origin TEXT NOT NULL, client_req_no TEXT,"
                "  match_evidence TEXT NOT NULL, synced_at TEXT,"
                "  UNIQUE (install_code)"
                ")"
            )
            # 同一安装期的确认请求只落一次；提交中断后重试会得到同一确认号。
            db.execute(
                "CREATE TABLE IF NOT EXISTS install_confirm_requests ("
                "  client_req_no TEXT PRIMARY KEY, install_code TEXT NOT NULL,"
                "  confirmation_no TEXT, state TEXT NOT NULL,"
                "  received_at TEXT NOT NULL, updated_at TEXT NOT NULL,"
                "  attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,"
                "  matched_evidence TEXT"
                ")"
            )
            # 旧写入接口推过来的同步尝试：失败只记在同步侧，旧端回执不动。
            db.execute(
                "CREATE TABLE IF NOT EXISTS install_confirm_syncs ("
                "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "  confirmation_no TEXT NOT NULL, stage TEXT NOT NULL,"
                "  outcome TEXT NOT NULL, attempt INTEGER NOT NULL,"
                "  attempted_at TEXT NOT NULL, message TEXT"
                ")"
            )
            # 校验员办完一笔校验/确认的回执；一个请求号只出一张。
            # receipt_no 是这张回执自己的编号，verification_ref 是核验所依据的
            # 旧受理号/本轮确认号，两者分开，旧回执不会冒充新回执。
            db.execute(
                "CREATE TABLE IF NOT EXISTS strain_receipts ("
                "  client_req_no TEXT PRIMARY KEY, receipt_no TEXT NOT NULL,"
                "  action TEXT NOT NULL, install_code TEXT NOT NULL, sample_no TEXT,"
                "  verification_ref TEXT, confirmation_kind TEXT NOT NULL,"
                "  sensor_no TEXT NOT NULL, issued_at TEXT NOT NULL, issued_by TEXT,"
                "  verification TEXT NOT NULL"
                ")"
            )
            # 旧端已受理的确认不提供新回执号，纳管时必须逐笔重新核发。
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )
        self.restore_installation_seed()

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def write(self, sql: str, params: tuple = ()) -> None:
        """写单条；已有模块写事务时并入该事务，避免同连接外再开写库锁。"""
        active = self.active.get()
        if active is not None:
            active[0].execute(sql, params)
            return
        with closing(self.connect()) as db, db:
            db.execute(sql, params)

    def execute_read(self, sql: str, params: tuple = ()):
        """读查询也优先用事务内连接，保证看到一个事务的快照。"""
        active = self.active.get()
        if active is not None:
            return active[0].execute(sql, params).fetchall()
        with closing(self.connect()) as db:
            return db.execute(sql, params).fetchall()

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def find_by_field(self, module, field: str, value: str):
        """按字段值查找记录（返回第一条匹配项）。"""
        for row in self.rows(module):
            if str(row.get(field, "")) == value:
                return row
        return None

    def list_by_field(self, module, field: str, value: str):
        """按字段值查找所有匹配记录。"""
        return [
            row for row in self.rows(module)
            if str(row.get(field, "")) == value
        ]

    def add_cross_ref(self, source_module: str, source_id: int,
                      target_module: str, target_id: int, ref_type: str):
        """添加跨模块引用关系。"""
        self.add_cross_refs([(source_module, source_id, target_module, target_id, ref_type)])

    def add_cross_refs(self, links):
        """一次写入多条引用，常用于把一条采集单的匹配证据全部落库。"""
        active = self.active.get()
        db = active[0] if active else None
        if db is not None:
            db.executemany("INSERT OR IGNORE INTO cross_refs VALUES (?,?,?,?,?)", links)
            return
        with closing(self.connect()) as db, db:
            db.executemany("INSERT OR IGNORE INTO cross_refs VALUES (?,?,?,?,?)", links)

    def remove_cross_ref(self, source_module: str, source_id: int,
                         target_module: str, target_id: int, ref_type: str):
        with closing(self.connect()) as db, db:
            db.execute(
                "DELETE FROM cross_refs WHERE source_module=? AND source_id=? "
                "AND target_module=? AND target_id=? AND ref_type=?",
                (source_module, source_id, target_module, target_id, ref_type),
            )

    def delete_cross_refs(self, source_module: str, source_id: int, ref_type: str):
        """按引用类型清理旧关联，保证同一采集单的匹配证据可重建而不重复。"""
        active = self.active.get()
        db = active[0] if active else None
        if db is not None:
            db.execute(
                "DELETE FROM cross_refs WHERE source_module=? AND source_id=? AND ref_type=?",
                (source_module, source_id, ref_type),
            )
            return
        with closing(self.connect()) as db, db:
            db.execute(
                "DELETE FROM cross_refs WHERE source_module=? AND source_id=? AND ref_type=?",
                (source_module, source_id, ref_type),
            )

    def get_cross_refs(self, module: str, entry_id: int):
        """获取某个记录的所有跨模块引用（出向+入向）。"""
        with closing(self.connect()) as db:
            outgoing = db.execute(
                "SELECT target_module, target_id, ref_type FROM cross_refs "
                "WHERE source_module=? AND source_id=?",
                (module, entry_id),
            ).fetchall()
            incoming = db.execute(
                "SELECT source_module, source_id, ref_type FROM cross_refs "
                "WHERE target_module=? AND target_id=?",
                (module, entry_id),
            ).fetchall()
        result = {"outgoing": [], "incoming": []}
        for tm, tid, rt in outgoing:
            target = self.find(tm, tid) if tid else None
            result["outgoing"].append({
                "module": tm, "id": tid, "ref_type": rt,
                "summary": self._summary(tm, target) if target else None,
            })
        for sm, sid, rt in incoming:
            source = None
            for row in self.rows(sm):
                if row["id"] == sid:
                    source = row
                    break
            result["incoming"].append({
                "module": sm, "id": sid, "ref_type": rt,
                "summary": self._summary(sm, source) if source else None,
            })
        return result

    @staticmethod
    def _summary(module, row):
        """从记录中提取摘要信息。"""
        title_fields = {
            "bridge_register": "桥梁名称",
            "sensor_deploy": "传感器编号",
            "strain_data": "记录编号",
            "vibration_data": "记录编号",
            "displacement_data": "记录编号",
            "inspection_task": "任务编号",
            "defect_record": "病害编号",
            "repair_plan": "方案编号",
            "load_test": "试验编号",
            "corrosion_monitor": "记录编号",
            "cable_force": "记录编号",
            "temperature_monitor": "记录编号",
            "tendon_monitor": "记录编号",
            "damage_predict": "预测编号",
            "bearing_monitor": "记录编号",
            "wind_monitor": "记录编号",
            "expansion_joint": "记录编号",
            "crack_monitor": "记录编号",
            "ai_model_config": "模型名称",
            "report_generate": "报告编号",
        }
        field = title_fields.get(module)
        if field:
            return f"{row.get(field, '')} ({row.get('status', '')})"
        return f"id={row.get('id')} ({row.get('status', '')})"

    def get_bridge_related(self, bridge_name: str):
        """获取某个桥梁的所有关联业务数据。"""
        modules_to_check = [
            "sensor_deploy", "strain_data", "vibration_data", "displacement_data",
            "inspection_task", "defect_record", "repair_plan", "load_test",
            "corrosion_monitor", "cable_force", "temperature_monitor",
            "tendon_monitor", "damage_predict", "bearing_monitor",
            "wind_monitor", "expansion_joint", "crack_monitor",
            "report_generate",
        ]
        # 模块匹配桥梁名称的字段
        match_fields = {
            "sensor_deploy": ["安装位置", "备注说明"],
            "repair_plan": ["对应病害"],  # 需要二次匹配
        }
        result = {}
        with closing(self.connect()) as db:
            for m_name in modules_to_check:
                rows = self.read(db, m_name)
                fields_to_check = match_fields.get(m_name, ["对应桥梁", "桥梁名称"])
                matches = []
                for row in rows:
                    if any(
                        bridge_name in str(row.get(f, ""))
                        for f in fields_to_check
                    ):
                        matches.append(row)
                if matches:
                    result[m_name] = matches
        # 维修方案需要二次匹配：通过对应病害 -> 病害的对应桥梁
        if "repair_plan" not in result:
            defect_by_bridge = result.get("defect_record", [])
            defect_nos = {d.get("病害编号") for d in defect_by_bridge}
            repair_rows = [
                row for row in store.rows("repair_plan")
                if row.get("对应病害", "") in defect_nos
            ]
            if repair_rows:
                result["repair_plan"] = repair_rows
        return result

    # ===== 安装身份：安装期、历史采集单、确认回执 =====

    @staticmethod
    def utc_now() -> str:
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    def restore_installation_seed(self):
        """示例安装期/历史采集/旧端确认只在首次建库时灌入，已有数据不覆盖。"""
        from app.seed import (
            INSTALL_SEED_CONFIRMATIONS, INSTALL_SEED_SAMPLES, INSTALL_SEED_SENSORS,
        )

        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM sensor_installations").fetchone()[0]:
                return
            now = self.utc_now()
            db.executemany(
                "INSERT INTO sensor_installations (install_code, sensor_no, install_seq,"
                " install_position, install_start, install_end, sensor_id, status,"
                " binding_status, binding_source, migrated_at, migrated_by)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (code, no, seq, position, start, end, sid, status, "已迁移", "登记号迁移", now, "迁移任务")
                    for code, no, seq, position, start, end, sid, status in INSTALL_SEED_SENSORS
                ],
            )
            db.executemany(
                "INSERT INTO strain_samples (sample_no, sample_date, install_code,"
                " legacy_sensor_no, binding_status, binding_source, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                [
                    (sample_no, date, code, legacy_no,
                     "已绑定" if code else "待核", "登记号迁移", now)
                    for sample_no, date, code, legacy_no in INSTALL_SEED_SAMPLES
                ],
            )
            db.executemany(
                "INSERT INTO install_confirmations (confirmation_no, install_code,"
                " sensor_no, confirmed_at, confirmed_by, origin, client_req_no,"
                " match_evidence, synced_at) VALUES (?,?,?,?,?,?,?,?,?)",
                [
                    (no, code, sensor_no, at, by, "旧写入接口", "legacy",
                     "旧端受理确认号，按当时安装期归属", synced)
                    for no, code, sensor_no, at, by, synced in INSTALL_SEED_CONFIRMATIONS
                ],
            )
            db.executemany(
                "INSERT INTO installation_data_refs (install_code, module, record_no,"
                " ref_type, evidence, bound_at) VALUES (?,?,?,?,?,?)",
                [
                    (code, "strain_data", sample_no, "历史采集单",
                     "登记号迁移保留原编号/日期，不回写当前地址", now)
                    for sample_no, _date, code, _legacy in INSTALL_SEED_SAMPLES if code
                ],
            )
            # 旧确认的同步失败如实留痕：旧端已办，同步到待校验清单未成功。
            db.execute(
                "INSERT INTO install_confirm_syncs (confirmation_no, stage, outcome,"
                " attempt, attempted_at, message) VALUES (?,?,?,?,?,?)",
                ("CONF-003-OLD", "旧写入接口→应变待校验清单", "失败", 1, now,
                 "旧安装期已拆除，当前传感器记录指向新安装期，按编号/当前地址同步会串期"),
            )

    def installations(self) -> list[dict]:
        """安装期视图：一轮安装一条，附历史采集量与待核量、已有确认与请求状态。"""
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT install_code, sensor_no, install_seq, install_position,"
                " install_start, install_end, sensor_id, status, binding_status,"
                " binding_source, migrated_at, migrated_by"
                " FROM sensor_installations ORDER BY sensor_no, install_seq"
            ).fetchall()
            sample_rows = db.execute(
                "SELECT install_code, COUNT(*),"
                " SUM(CASE WHEN binding_status='待核' THEN 1 ELSE 0 END)"
                " FROM strain_samples GROUP BY install_code"
            ).fetchall()
            samples = {code: [0, 0] for code in (row[0] for row in rows)}
            for code, count, pending in sample_rows:
                samples[code] = [count, pending or 0]
            confirmations = dict(db.execute(
                "SELECT install_code, confirmation_no FROM install_confirmations"
            ).fetchall())
            request_rows = db.execute(
                "SELECT client_req_no, install_code, confirmation_no, state,"
                " received_at, updated_at, attempts, last_error, matched_evidence"
                " FROM install_confirm_requests ORDER BY received_at, client_req_no"
            ).fetchall()
            unattached = db.execute(
                "SELECT COUNT(*) FROM strain_samples WHERE install_code=''"
            ).fetchone()[0]
        requests: dict[str, list[dict]] = {}
        for row in request_rows:
            requests.setdefault(row[1], []).append(dict(zip(CONFIRM_REQUEST_KEYS, row)))
        result = []
        for row in rows:
            code = row[0]
            count, pending = samples.get(code, [0, 0])
            result.append(dict(
                **dict(zip(INSTALLATION_KEYS, row)),
                sample_count=count, pending_review=pending,
                confirmation_no=confirmations.get(code),
                confirm_requests=requests.get(code, []),
            ))
        return result, unattached

    def confirm_for(self, install_code: str) -> dict | None:
        rows = self.execute_read(
            "SELECT confirmation_no, install_code, sensor_no, confirmed_at,"
            " confirmed_by, origin, client_req_no, match_evidence, synced_at"
            " FROM install_confirmations WHERE install_code=?",
            (install_code,),
        )
        return dict(zip(INSTALL_CONFIRMATION_KEYS, rows[0])) if rows else None

    def install_view(self, install_code: str, *, include_unbound: bool = True) -> dict | None:
        """按安装期查询：历史采集单、旧端确认、新请求、同步留痕和回执一屏核对。

        当前地址不参与任何反推：只读安装期自带的当时位置。
        """
        with closing(self.connect()) as db:
            install_row = db.execute(
                "SELECT install_code, sensor_no, install_seq, install_position,"
                " install_start, install_end, sensor_id, status, binding_status,"
                " binding_source, migrated_at, migrated_by"
                " FROM sensor_installations WHERE install_code=?",
                (install_code,),
            ).fetchone()
            if not install_row:
                return None
            sample_rows = db.execute(
                "SELECT sample_no, sample_date, install_code, legacy_sensor_no,"
                " binding_status, binding_source, binding_evidence, verified_at"
                " FROM strain_samples WHERE install_code=?"
                " ORDER BY sample_date, sample_no",
                (install_code,),
            ).fetchall()
            request_rows = db.execute(
                "SELECT client_req_no, install_code, confirmation_no, state,"
                " received_at, updated_at, attempts, last_error, matched_evidence"
                " FROM install_confirm_requests WHERE install_code=?"
                " ORDER BY received_at, client_req_no",
                (install_code,),
            ).fetchall()
            receipts = db.execute(
                "SELECT client_req_no, receipt_no, action, install_code, sample_no,"
                " verification_ref, confirmation_kind, sensor_no, issued_at, issued_by,"
                " verification FROM strain_receipts WHERE install_code=?"
                " ORDER BY issued_at, client_req_no",
                (install_code,),
            ).fetchall()
            data_refs = db.execute(
                "SELECT module, record_no, ref_type, evidence, bound_at"
                " FROM installation_data_refs WHERE install_code=? ORDER BY bound_at",
                (install_code,),
            ).fetchall()
            sync_rows = db.execute(
                "SELECT confirmation_no, stage, outcome, attempt, attempted_at, message"
                " FROM install_confirm_syncs WHERE confirmation_no IN ("
                "  SELECT confirmation_no FROM install_confirmations WHERE install_code=?"
                " ) ORDER BY attempted_at, id",
                (install_code,),
            ).fetchall()
            view = dict(
                **dict(zip(INSTALLATION_KEYS, install_row)),
                samples=[dict(zip(STRAIN_SAMPLE_KEYS, row)) for row in sample_rows],
                legacy_confirmation=self._confirm_row(db, install_code),
                confirm_requests=[
                    dict(zip(CONFIRM_REQUEST_KEYS, row)) for row in request_rows
                ],
                receipts=[dict(zip(STRAIN_RECEIPT_KEYS, row)) for row in receipts],
                data_refs=[
                    dict(zip(("module", "record_no", "ref_type", "evidence", "bound_at"), row))
                    for row in data_refs
                ],
                sync_attempts=[
                    dict(zip(("confirmation_no", "stage", "outcome", "attempt",
                              "attempted_at", "message"), row))
                    for row in sync_rows
                ],
            )
        if include_unbound:
            # 迁移期有歧义、尚未绑定任何安装期的采集单单独列出，仍待核，
            # 不按传感器编号的当前地址并进任何一期。
            with closing(self.connect()) as db:
                unattached = db.execute(
                    "SELECT sample_no, sample_date, legacy_sensor_no, binding_status,"
                    " binding_source FROM strain_samples"
                    " WHERE install_code='' ORDER BY sample_date, sample_no"
                ).fetchall()
                current = db.execute(
                    "SELECT install_position, install_end FROM sensor_installations"
                    " WHERE sensor_no=? ORDER BY install_seq DESC LIMIT 1",
                    (install_row[1],),
                ).fetchone()
        view["unattached_samples"] = [
            dict(zip(("sample_no", "sample_date", "legacy_sensor_no",
                      "binding_status", "binding_source"), row))
            for row in unattached
        ]
        view["current_position_hint"] = (
            current[0] if current else None
        )
        view["has_open_round"] = bool(current and current[1] is None)
        return view

    @staticmethod
    def _confirm_row(db, install_code: str) -> dict | None:
        row = db.execute(
            "SELECT confirmation_no, install_code, sensor_no, confirmed_at,"
            " confirmed_by, origin, client_req_no, match_evidence, synced_at"
            " FROM install_confirmations WHERE install_code=?",
            (install_code,),
        ).fetchone()
        return dict(zip(INSTALL_CONFIRMATION_KEYS, row)) if row else None

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
