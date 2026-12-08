# 桥梁健康监测智能分析系统

桥梁工程师、检测技师和结构分析师共同监测桥梁健康状态，采集传感器数据，AI模型分析结构损伤趋势后按规范生成评估报告。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 安装期迁移

传感器编号只标识设备，可以随设备搬迁复用。存量部署编号迁移后，每一轮实际安装是一条
独立安装期（`install_code`），带自己的期次、当时安装位置和归属：

- 历史采集单保留原传感器编号与采集日期，只通过安装引用挂到当时安装期，不按当前地址反推。
- 旧端（旧写入接口）已受理的安装确认保留原确认号，同步到待校验清单失败也留在同步留痕里。
- 新部署确认后把待校验行写入应变清单，确认号归本轮；同请求号重复提交或中断重试只记一次。
- 时期有歧义的采集单仍为待核，日期只落唯一安装期时才能明确时期继续办理。

后端接口：

| 接口 | 说明 |
| --- | --- |
| `GET /api/migrations/installations` | 迁移视图，存量编号 → 安装期引用 |
| `GET /api/installs` | 安装期总表（含待核采样数） |
| `GET /api/installs/{install_code}` | 单个安装期视图（旧受理号、采集单、同步留痕、回执） |
| `GET /api/installs/{install_code}/evidence` | 已实际匹配过的安装证据 |
| `POST /api/installs/{install_code}/legacy-strain` | 按旧受理号办历史应变核定，出回执 |
| `POST /api/installs/{install_code}/confirm` | 新一轮安装确认，落入应变待校验清单 |
| `POST /api/installs/{install_code}/retry-confirm` | 中断后重试，沿用原请求 |
| `POST /api/installs/{install_code}/displacement` | 为新安装期办理本轮位移读数 |
| `POST /api/installs/{install_code}/resolve-sample` | 歧义采集单明确时期后继续办理 |

前端进入「安装期迁移」页可查看 SENS-003 两轮安装：旧轮（珠江南侧支座，旧受理号
`CONF-003-OLD`）与历史应变核定，新轮（黄河大桥北支座）的独立确认与本轮位移回执。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 桥梁档案 | `bridge_register` | 桥梁档案 | 桥梁编号、桥梁名称、结构类型 |
| 传感器部署 | `sensor_deploy` | 传感器档案 | 传感器编号、传感器类型、安装位置 |
| 应变数据 | `strain_data` | 应变记录 | 记录编号、传感器编号、应变值 |
| 振动数据 | `vibration_data` | 振动记录 | 记录编号、传感器编号、振动频率 |
| 位移监测 | `displacement_data` | 位移记录 | 记录编号、传感器编号、水平位移 |
| 巡检任务 | `inspection_task` | 巡检任务 | 任务编号、对应桥梁、巡检类型 |
| 病害记录 | `defect_record` | 病害记录 | 病害编号、对应桥梁、病害类型 |
| 维修方案 | `repair_plan` | 维修方案 | 方案编号、对应病害、维修工艺 |
| 荷载试验 | `load_test` | 试验记录 | 试验编号、对应桥梁、试验类型 |
| 腐蚀监测 | `corrosion_monitor` | 腐蚀记录 | 记录编号、对应桥梁、检测部位 |
| 索力监测 | `cable_force` | 索力记录 | 记录编号、对应桥梁、拉索编号 |
| 温度监测 | `temperature_monitor` | 温度记录 | 记录编号、对应桥梁、测点位置 |
| 预应力监测 | `tendon_monitor` | 预应力记录 | 记录编号、对应桥梁、钢束编号 |
| 损伤预测 | `damage_predict` | 预测结果 | 预测编号、对应桥梁、预测模型 |
| 支座监测 | `bearing_monitor` | 支座记录 | 记录编号、对应桥梁、支座编号 |
| 风振监测 | `wind_monitor` | 风振记录 | 记录编号、对应桥梁、风速值 |
| 伸缩缝监测 | `expansion_joint` | 伸缩缝记录 | 记录编号、对应桥梁、缝编号 |
| 裂缝监测 | `crack_monitor` | 裂缝记录 | 记录编号、对应桥梁、裂缝位置 |
| AI模型配置 | `ai_model_config` | 模型配置 | 模型编号、模型名称、预测目标 |
| 报告生成 | `report_generate` | 评估报告 | 报告编号、对应桥梁、报告类型 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
