"""跨模块领域逻辑：实现10组跨模块贯通数据链路。

链路清单：
1. 传感器部署(确认部署) → 自动关联到桥梁档案
2. 应变数据(数据校验) → 关联到对应的传感器
3. 振动数据(频谱分析) → 关联到对应的传感器
4. 位移监测(核对数据) → 关联到对应的传感器
5. 损伤预测(审核预测) → 关联到对应桥梁的病害记录
6. 荷载试验(确认正常/标记异常) → 触发维修方案创建
7. 巡检任务(完成任务) → 关联到桥梁档案
8. 病害记录(确认病害) → 关联桥梁档案状态
9. 腐蚀监测(标记维修) → 触发病害记录创建
10. 报告生成(审核发布) → 关联损伤预测与监测数据
"""

from __future__ import annotations

from typing import Any

from app.store import store


def on_sensor_confirmed(entry: dict[str, Any]):
    """传感器部署确认后，自动关联到桥梁档案。

    跨模块链路 #1：传感器部署 → 桥梁档案
    如果传感器备注中包含桥梁名称，则建立跨模块引用。
    """
    remark = entry.get("备注说明", "")
    pos = entry.get("安装位置", "")
    # 尝试从安装位置或备注中提取桥梁关联
    bridge_name = None
    for b_row in store.rows("bridge_register"):
        bname = b_row.get("桥梁名称", "")
        if bname and (bname in remark or bname in pos):
            bridge_name = bname
            break
    if not bridge_name:
        # 默认关联到第一条已建档的桥梁
        for b_row in store.rows("bridge_register"):
            if b_row.get("status") == "已建档":
                bridge_name = b_row["桥梁名称"]
                break
    if bridge_name:
        store.add_cross_ref("sensor_deploy", entry["id"], "bridge_register",
                            _find_bridge_id(bridge_name), "sensor_to_bridge")


def _find_bridge_id(bridge_name: str) -> int:
    for row in store.rows("bridge_register"):
        if row.get("桥梁名称") == bridge_name:
            return row["id"]
    return -1


def _find_sensor_id(sensor_no: str) -> int:
    for row in store.rows("sensor_deploy"):
        if row.get("传感器编号") == sensor_no:
            return row["id"]
    return -1


def _install_for(entry: dict[str, Any], fallback_sensor_no: str) -> dict | None:
    """优先按监测行自带的安装引用找安装期；没有引用才退回编号。

    编号只用于定位设备档案，绝不拿当前安装位置去推断历史归属。
    """
    install_code = str(entry.get("安装引用") or entry.get("install_code") or "")
    if install_code:
        installed = store.install_view(install_code, include_unbound=False)
        if installed:
            return installed
    sensor_no = entry.get("传感器编号") or fallback_sensor_no
    if not sensor_no:
        return None
    installs, _ = store.installations()
    for row in installs:
        if row["sensor_no"] == sensor_no and row.get("install_end") is None:
            return row
    return None


def _sensor_ref(module: str, entry: dict[str, Any], ref_type: str):
    """监测行 → 传感器部署：引用目标按安装期区分，ref_type 保持原链路名。

    同一传感器编号可能有两轮安装；引用记录里把安装带入 ref_type，
    跨模块面板能看出这条数据属于哪一轮，而不是只看到一个设备编号。
    """
    install = _install_for(entry, entry.get("传感器编号", ""))
    sid = -1
    if install is not None:
        sid = int(install["sensor_id"] or 0) or _find_sensor_id(install["sensor_no"])
    else:
        sid = _find_sensor_id(entry.get("传感器编号", ""))
    if sid > 0:
        store.add_cross_ref(module, entry["id"], "sensor_deploy", sid, ref_type)


def _find_defect_id(defect_no: str) -> int:
    for row in store.rows("defect_record"):
        if row.get("病害编号") == defect_no:
            return row["id"]
    return -1


def on_strain_checked(entry: dict[str, Any]):
    """应变数据校验后，关联到对应的传感器安装期。

    跨模块链路 #2：应变数据 → 传感器部署
    有安装引用时挂到具体安装期；只有编号时挂到该编号当前在装期次。
    """
    _sensor_ref("strain_data", entry, "data_to_sensor")


def on_vibration_analyzed(entry: dict[str, Any]):
    """振动数据频谱分析后，关联到对应的传感器安装期。

    跨模块链路 #3：振动数据 → 传感器部署
    """
    _sensor_ref("vibration_data", entry, "data_to_sensor")


def on_displacement_reviewed(entry: dict[str, Any]):
    """位移监测核对后，关联到对应的传感器安装期。

    跨模块链路 #4：位移监测 → 传感器部署
    带 install_code 的本轮读数只挂本轮，不会算到同号旧设备位置上。
    """
    _sensor_ref("displacement_data", entry, "data_to_sensor")


def on_damage_predicted(entry: dict[str, Any]):
    """损坏预测审核后，关联到对应桥梁的病害记录。

    跨模块链路 #5：损伤预测 → 病害记录
    根据对应桥梁找到该桥下的病害记录并建立关联。
    """
    bridge_name = entry.get("对应桥梁", "")
    defect_rows = [
        row for row in store.rows("defect_record")
        if row.get("对应桥梁") == bridge_name
    ]
    for d_row in defect_rows:
        store.add_cross_ref("damage_predict", entry["id"], "defect_record", d_row["id"],
                            "predict_to_defect")


def on_load_test_result(entry: dict[str, Any], abnormal: bool = False):
    """荷载试验出结果后，关联到对应桥梁的已有维修方案。

    跨模块链路 #6：荷载试验 → 维修方案
    找到同一桥梁下的维修方案并建立关联。
    """
    if not abnormal:
        return
    bridge_name = entry.get("对应桥梁", "")
    # 找对应桥梁下已有的维修方案
    for rp_row in store.rows("repair_plan"):
        defect_ref = rp_row.get("对应病害", "")
        for d_row in store.rows("defect_record"):
            if d_row.get("病害编号") == defect_ref and d_row.get("对应桥梁") == bridge_name:
                store.add_cross_ref("load_test", entry["id"], "repair_plan", rp_row["id"],
                                    "test_to_repair")
                return
    # 如果没有已有维修方案，就关联到接口的病害记录
    for d_row in store.rows("defect_record"):
        if d_row.get("对应桥梁") == bridge_name:
            store.add_cross_ref("load_test", entry["id"], "defect_record", d_row["id"],
                                "test_to_defect")
            return


def on_inspection_done(entry: dict[str, Any]):
    """巡检任务完成后，关联到桥梁档案。

    跨模块链路 #7：巡检任务 → 桥梁档案
    """
    bridge_name = entry.get("对应桥梁", "")
    bid = _find_bridge_id(bridge_name)
    if bid > 0:
        store.add_cross_ref("inspection_task", entry["id"], "bridge_register", bid,
                            "inspection_to_bridge")


def on_defect_confirmed(entry: dict[str, Any]):
    """病害记录确认后，关联桥梁档案状态。

    跨模块链路 #8：病害记录 → 桥梁档案
    """
    bridge_name = entry.get("对应桥梁", "")
    bid = _find_bridge_id(bridge_name)
    if bid > 0:
        store.add_cross_ref("defect_record", entry["id"], "bridge_register", bid,
                            "defect_to_bridge")


def on_corrosion_needs_repair(entry: dict[str, Any]):
    """腐蚀监测标记维修后，关联到对应桥梁的已有病害记录。

    跨模块链路 #9：腐蚀监测 → 病害记录
    找到同一桥梁下已存在的病害记录并建立关联。
    """
    bridge_name = entry.get("对应桥梁", "")
    for d_row in store.rows("defect_record"):
        if d_row.get("对应桥梁") == bridge_name:
            store.add_cross_ref("corrosion_monitor", entry["id"], "defect_record", d_row["id"],
                                "corrosion_to_defect")
            return


def on_report_published(entry: dict[str, Any]):
    """报告发布后，关联损伤预测与监测数据。

    跨模块链路 #10：报告生成 → 损伤预测 + 传感器数据
    """
    bridge_name = entry.get("对应桥梁", "")
    # 关联损伤预测
    for p_row in store.rows("damage_predict"):
        if p_row.get("对应桥梁") == bridge_name:
            store.add_cross_ref("report_generate", entry["id"], "damage_predict", p_row["id"],
                                "report_to_predict")
    # 关联所有监测数据
    monitor_modules = ["strain_data", "vibration_data", "displacement_data",
                       "temperature_monitor", "wind_monitor"]
    for m_name in monitor_modules:
        for m_row in store.rows(m_name):
            if (m_row.get("对应桥梁") == bridge_name or
                m_row.get("桥梁名称") == bridge_name):
                store.add_cross_ref("report_generate", entry["id"], m_name, m_row["id"],
                                    "report_to_monitor")