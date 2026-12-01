# 水域生态巡护记录

巡护员、监测员和河长在移动端中记录水域生态巡护路线、水质采样与岸线变化，支持离线工作、断网回传和现场照片归档。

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

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 巡护路线 | `patrol_route` | 路线 | 路线名称、起止点位、巡护频次 |
| 水质采样 | `water_sample` | 采样记录 | 采样点、pH值、溶解氧 |
| 岸线变化 | `bankline` | 岸线记录 | 观测点位、变化类型、变化幅度 |
| 物种观察 | `species` | 物种记录 | 物种名称、个体数量、观察生境 |
| 气象观测 | `weather` | 气象记录 | 观测时间、气温、风速 |
| 现场影像 | `photo` | 影像记录 | 拍摄位置、拍摄时间、图片描述 |
| 污染事件 | `pollution` | 事件记录 | 事件描述、发现位置、污染类型 |
| 监测设备 | `device` | 设备 | 设备编号、设备类型、安装位置 |
| 离线同步 | `offline_sync` | 同步队列 | 同步类型、数据条数、创建时间 |
| 任务派发 | `dispatch` | 任务单 | 任务内容、指派人员、执行时段 |
| 月度简报 | `report` | 简报 | 简报周期、覆盖河段、异常项数 |
| 整改督办 | `rectify` | 整改单 | 整改事项、责任单位、整改期限 |
| 季度评估 | `season_report` | 评估报告 | 评估指标、数据来源、评分结果 |
| 本底调查 | `baseline` | 调查记录 | 调查区域、调查方法、调查人员 |
| 预警阈值 | `warning` | 阈值配置 | 监测指标、预警上限、预警下限 |
| 巡护船艇 | `vehicle` | 船艇记录 | 船艇编号、船艇类型、巡航里程 |
| 协调会议 | `meeting` | 会议记录 | 会议主题、参会单位、决议事项 |
| 界桩标识 | `marker` | 界桩 | 界桩编号、经纬度、设置日期 |
| 随行采样包 | `sampling_packet` | 采样包 | 包编号、任务单号、任务确认号 |
| 封路更正 | `sampling_notice` | 采样通告 | 封闭瓶位、替代瓶位、修订号 |
| 交付凭据 | `sampling_delivery` | 交付凭据 | 资料摘要、修订号、核认状态 |

## 随行采样包（移动端）

水质采样页之外的独立入口 `/sampling_packet`（导航「随行采样包」），
面向预定的采样任务导出随行资料：

- 一次导出包含 `S1` 1号浅滩与 `S2` 2号码头两段及全部瓶位地点；两段必须同属
  一个任务确认（如 `CONF-0005`），半包或混入另一趟点位会被 `approve` 拒绝。
- 晚到的封路更正（`POST /api/sampling/packets/{id}/notices`）只封闭北侧瓶位
  （如 `A3`），南岸已批准备用瓶位（`A4`）仍可用于现场核对和采样。
- 资料包自带任务单和每支样瓶地点，手机打开文件即可离线核对；
  `GET /api/sampling/exports/{id}/manifest` 可按导出编号找回完整资料。
- 下载支持 `Range` / `offset` 断点续传；若封路更正晚于资料版本，
  下载返回 409，需按最新修订号重新导出。
- 断网时按包登记样瓶：`POST /api/offline/sync` 中带 `_packet_id`、
  `_delivery_ticket`、`_bottle` 的条目按「包 + 任务确认 + 瓶号」幂等，
  A3 重复回传只记一次；封闭瓶位不能作为实采凭据登记。
- 复网后在任务派发 `POST /api/sampling/tasks/{task_id}/recognize` 按同一任务
  核认本次采样并消费交付凭据；同一任务重试不重复记账，其他任务不能复用凭据。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
