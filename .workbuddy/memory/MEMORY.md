# 项目长期记忆 · NicheSpirit

## 当前方向（2026-09-21 起）
- **个人生活信息汇集中心**（取代早期「社区+tag」「Web多端」愿景）：解放碎片时间+促健康。个人主体；类目=工具>健康管理(主营)+商业服务>环保回收。维持小程序单一前端（Web多端已放弃：Web Bluetooth 在 iOS 全域+微信内置浏览器均不支持，详见 `docs/decisions/web-multiterminal-drop.md`）。
- 防丢 tag / 学习社区 / UGC 暂缓；知识库改为「个人知识库」(WeKnora,腾讯开源,REST `/api/query`,可私有化→自建+后端代理)。MVP：M0 健康聚合主页→M1 新闻热榜→M2 知识库→M3 取件码。详见 `docs/history/lifehub-feasibility.md`。

## 硬约束（已核实，勿重复踩坑）
- **个人主体禁止一切 UGC**（发帖/评论/投稿公示/他人可见=驳回，仅纯工具）；平台/多商户小程序仅限企业主体；2026起须ICP备案；PIPL义务不豁免；平台收款须企业商户号+分账。跨用户内容/共建即须升企业。「名义个人使用」隐瞒类目可永久封禁。当前类目「环保回收」若实际非此=冒用高风险。详见 `overview-multitenant-feasibility.md`。
- **个人小程序不支持 web-view**（官方）→ 设备/知识库管理只能原生页或独立H5。罗技 G304 直控不可行（Lightspeed 2.4G私有/非BLE/无公开API/无WebHID）→放弃。
- **快递取件码**：顺丰/中通/圆通/申通/韵达/极兔官方API均不对个人开放（需企业资质+客户编码），聚合(快递100/鸟)亦需企业认证付费→个人小程序无法自动拉取；M3首发「手动录入+短信截图OCR」。详见 `overview-courier-api-research.md`。
- **后端鉴权 token 制**：`Depends(get_current_user)` 从 Authorization 取用户，忽略 query 的 `user_id`；`withUser()?user_id=` 与 `share.create.from_user_id` 为无害冗余。
- **禁止改数据库表结构**（项目硬约束）；SQL 用 utf8mb4+InnoDB、仅逻辑外键、审计字段全量保留。

## 架构约定
- **唯一数据出口 `services/api.js`**：所有页面/服务经它，`pages/*` 零 `callContainer` 直调（P2全期44处已收敛，详见 `docs/history/api-consolidation-p2.md`）。`share.revoke` 的 `share_id` 必须走 URL query（body传参422）；`updateExpiry` 走 body 正确。
- **网络层** `utils/cloud_request.js`：401单飞无感刷新、退避重试、cloud/local/prod 模式；勿手动拼 Authorization。**日志** `utils/logger.js`：release仅warn/error、调试/体验版全量，取代console.log。**错误中心** `services/errorHandler.js`：`handle(err,{toastMsg,configContent,onConfigMissing})` 收敛503引导配置/网络错误/401。
- **设备卡片** `components/device-card`+首页 `wx:for`；**设备key** `utils/device_keys.js` 的 `deviceKeyFor()`（禁写死 `cloudpets_cloudpets`）；**体脂算法** `utils/body_metrics.js` 纯函数+9个range class。setData 须变更检测（避免定时器全量setData）。
- 后端：FastAPI+SQLModel+MySQL(auto_home)+Redis；46端点(main.py+share_routes.py)。**无独立device表**——设备按 `(user_id,platform)` 聚合在 `systemconfig`，`device_key=f"{platform}_{device_name}"`；BLE 判定靠 `key='ble_address'` 存在。

## 设计系统
- 通用类收口 `miniprogram/styles/common.wxss`，`app.wxss` 顶部 @import；页面wxss仅作用于本页。主题页(login/settings深色、scale绿色)在各自wxss覆盖同名类；组件需 `styleIsolation:'apply-shared'`（js options+json 均设）。微信无CSS变量，keyframes集中 app.wxss。

## 后端配置 / 已知隐患
- auth bind 500 三层根因（凭证缺失→Redis宕机误报→部署缺seed）已全修复：完整链见 `docs/decisions/auth-bind-500-full-chain.md`。`init_db()` 内 `seed_global_configs()` 幂等seed 5条全局配置→`_load_global_configs()` 从DB读；schema_mysql.sql 仅首次建库（含DROP勿重复执行）。`redis_cache` 未连接静默返回default不抛异常。
- **待排期隐患**：`device_cache._build_cache` 以 platform 聚合，同用户同平台多设备互相覆盖（纯小程序也会触发）。
- **精简成果（2026-12-02）**：后端 10,375→6,851行、前端 13,726→12,469行；P0→P4 全量执行，详见 `overview-code-slimming-audit.md` §7。修改前快照 `D:\_NicheSpirit_snapshot_20261202`。
