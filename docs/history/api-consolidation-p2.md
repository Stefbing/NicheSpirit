# P2 全期实施记录：业务数据调用收敛到统一 API 层

> 归档合并自（2026-12-02）：`overview.md`（联调契约核对）、`overview-p2c.md`、`overview-p2d.md`、`overview-p2f.md`。
> 这是**已实施完成的历史记录**，保留供回溯；当前架构以 `services/api.js` 为唯一业务数据出口。

## 一、总目标与最终结果

让 `services/api.js` 成为小程序**唯一**业务数据网络出口，关闭「api.js + cloudRequest.callContainer」混用。

**P2 总收官**：feeder(7) + litterbox(2) + scale(5) + index(12) + app(2) + settings(6) + login(7) + config(3) = **44 处**数据类调用全部收敛到 `api.js`。
`callContainer` 现仅作为 `utils/cloud_request.js` 的内部实现存在；`pages/*` 内数据类 `callContainer` 计数 = **0**。

## 二、联调契约核对（静态路由比对）

- 方法：把 `api.js` 每个端点（路径 + 方法 + 请求体）与后端真实路由逐项比对。后端路由分散在 `main.py`（`@app.*`）与 `share_routes.py`（`APIRouter(prefix="/api/share")`）。
- 环境限制：本机无 fastapi/sqlmodel，且后端启动需 DB + Redis + 微信 appid/secret + 第三方账号，故采用**静态路由表比对**（解析全部路由装饰器）+ 关键请求体字段核对。

| 模块 | api.js 方法 | 后端路由 | 状态 |
|---|---|---|---|
| dashboard | get | GET /api/dashboard/data | ✅ |
| share | create/accept/list/manage-list/revoke/update-expiry/check-expired/pending-from-user | 8 条全部命中 | ✅ |
| cloudpets | getServingsToday/feedNow/getFeedingPlans/createPlan/updatePlan/deletePlan/getFeederStatus | 7 条命中 | ✅ |
| petkit | getDevices/getStats/getHistory/clean | 4 条命中 | ✅ |
| scale | getMembers/saveRecord | GET /api/scale/members、POST /api/scale/measurements | ✅ |
| familyMembers | update/create/remove | PUT/POST/DELETE /api/family-members(/:{member_id}) | ✅ |

> 脚本报的 2 个 "MISS"（`/api/cloudpets/plans/{id}`、`/api/family-members/{id}`）是**归一化假阳性**：脚本把 `${planId}` 替换成 `{id}`，后端写的是 `{plan_id}`/`{member_id}`；运行时替换真实 id 后命中，已人工确认。

## 三、P2-C：litterbox.js + scale.js

- **litterbox.js**：`fetchStats`→`api.petkit.getStats`、`cleanNow`→`api.petkit.clean`，回调式改 async/await，响应解析原样保留。
  - 顺带修复历史 bug：原判断 `response.data.status === 'success'`，但 `callContainer` 已解包到业务体，`response.data` 恒 `undefined` → **清理成功也永远弹"操作失败"**。改为 `result.status === 'success'` 后恢复。
- **scale.js**：5 处 `new Promise(callContainer)` 包裹 → 直接 `await api.*`：`loadMembers`→`api.scale.getMembers`、`autoSaveMeasurement`→`api.scale.saveRecord`、`saveMember` 编辑/新建→`api.familyMembers.update/create`、`deleteMember`→`api.familyMembers.remove`。响应解析零行为漂移。
- 验证：两页 `node --check` 通过；litterbox/scale 的 `callContainer`/`cloudRequest` 实际调用 = 0；日志 `console.error`→`logger.error`。

## 四、P2-D：首页 + 共享网关

范围纠偏：全库 grep 发现 `callContainer` 残留在 5 个文件（index 12 / app 2 / settings 6 / login 7 / config 3）。本轮做「首页 + 共享网关」全量收敛，剩余 16 处留 P2-F。

- **api.js 扩充**：新增 `devicesAPI`（add/remove/bindScale/getBoundScale）+ `familyMembers.list`，exports 补 `devices`。
- **app.js**：`fetchDashboardData`→`api.dashboard.get(shouldForceRefresh)`（保留启动 token 等待 `_startupRefreshPromise` 与 `_pendingRefreshKeys` 清空）、`loadScaleMembers`→`api.scale.getMembers`；app.js 零 `callContainer`。
- **index.js 12 处**：`onSubmitDeviceConfig`→`devices.add`、`initScaleSelfMember`→`familyMembers.list/create`、`confirmBindScale`→`devices.bindScale`、`_getBoundDeviceIds`→`devices.getBoundScale`、`deleteDevice`→`devices.remove`、`softDeleteScaleMembers`→`familyMembers.list/remove`、`doShare`/`_createShareAsync`→`share.create`、`checkPendingShareByFromUid`→`share.getPendingFromUser`、`acceptShare`→`share.accept`。唯一保留的 `cloudRequest` 引用是 logout 的 `resetRefreshState()`（非数据调用）。
- **分页/虚拟列表评估后不做**：典型设备数 ≤ 3，无渲染压力；包 `scroll-view` 会劣化下拉刷新/长按交互，ROI 低。仅当实测 10+ 设备卡顿再启动。

## 五、P2-F：settings / login / config 收尾

- **api.js 补方法**：新增 `auth` 组（silentLogin/bind/checkPhone/changePassword/deleteAccount）+ `system` 组（getConfig/saveConfig），exports 补 `system`。注：联调时删除的 `configAPI` 指向废弃的 `/api/config/*`，与真实的 `/api/system/config` 不是一回事。
- **三文件 16 处**：settings(6)→`share.getManageList/updateExpiry/revoke`、`auth.changePassword/deleteAccount`、`isScale?devices.bindScale:devices.add`；login(7)→3×`auth.silentLogin`、`auth.checkPhone`、3×`auth.bind`；config(3)→`system.getConfig/saveConfig`。顶部 `cloudRequest` require 移除、`console.*`→`logger`。
- **关键修正 `share.revoke`**：后端 `revoke_share(share_id: int)` 是裸查询参数，发 body 会 **422**。改为 `post('/api/share/revoke?share_id=${id}')`。`share.updateExpiry` 后端用 Pydantic 从 body 读，保持 body 正确。

## 六、零行为漂移的关键事实

`api.js` 的 `get/post/del/put` 直接 `return cloudRequest.callContainer(...)`，**透传同一个 promise**。因此 login.js 的 `catch` 依赖 `err?.statusCode`/`err?.data?.detail`（401→跳绑定页、409 DEVICE_BOUND→改绑弹窗、UNBOUND→注册流程）完全不变，各页响应解析（`res.shares`/`res.success`/`res.exists`/`res.token`）原样保留。

**已知无害冗余（记录备查，不改）**：
1. `withUser()` 追加的 `?user_id=` 被后端忽略（后端 `Depends(get_current_user)` 从 token 取用户），具误导性但改动涉及 12+ 调用点、无行为收益。
2. `share.create` 的 `from_user_id` 被后端忽略（`CreateShareRequest` 已移除该字段，改由 token 决定）。

## 七、联调中清除的死代码

`api.js` 曾含 8 个指向不存在/废弃端点的方法（无人调用但属"未来陷阱"），已全部删除：`auth.login`/`auth.register`（真实是 bind/silent-login）、`petkit.control`、`scale.getRecords`/`getTodayStats`、`dashboard.getCacheStats`/`invalidateCache`、`config.*`（`/api/config/*` 已废弃）。

## 八、遗留 / 局限

- **真机联调待用户执行**：本机无后端 + 微信开发者工具环境，全部为静态路由 + 请求体核对 + `node --check`。建议在含后端的开发机跑一遍：喂食器投喂/计划增删改、分享创建接受、猫厕所立即清理、体脂秤保存测量、设备增删/体脂秤绑定、登录（静默/绑定/改绑）、密码修改/注销、系统配置保存、503 未配置引导弹窗。
- **可选后续（未做）**：P2-E `app.js` 拆分（BLE 扫描/全局状态/pub-sub → `utils/ble_manager.js` + `services/store.js`）。
