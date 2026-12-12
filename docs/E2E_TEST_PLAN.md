# 端到端测试计划 — Video Summary App

覆盖现行产品功能、权限隔离、清理机制与本机部署回归。关联文档：[产品需求](PRD.md) · [验收标准](AC.md)。

## 1. 功能与安全回归场景

| 场景 | 验证要点 |
| --- | --- |
| E2E-01 账户与角色 | 首次进入展示「导入视频」页面，触发受保护功能或左下角入口弹出登录/注册窗口；注册支持选填用户名（留空默认取邮箱 `@` 前缀）并自动建立会话；每次新登录需密码、普通注册仅创建 USER 角色、管理员仅手动创建、密码哈希存储、认证限速。 |
| E2E-01A 账户设置、多账户与体验偏好 | 左下角账户弹出菜单默认展开多账户列表（可折叠/展开），最多同时保持 3 个已登录账户（超限提示并服务端 `409` 拦截），支持免密一键切换（回「导入视频」页并重置表单、同步主题与语言）、单独登出其他账户、移除已退出记录及底部退出当前账户至访客态（保留本地语言）；未登录时左下角提供轻量语言切换按钮且注册新账号继承当前语言；右侧「设置」弹窗为 Master-Detail 布局（顶部「账户」，下方「体验 / Experience」包含「外观」「语言」两项）；「账户」支持改用户名、验密改邮箱、验密改密码（保留当前会话并吊销其他会话）及验密硬删账户（拦截 `PROCESSING` 任务与最后一名活跃管理员，否则清除全部 DB 记录与私有存储媒体）；「外观」支持跟随系统及白/灰/黑主题切换与偏好同步；「语言」下拉支持 `简体中文` / `English`（无国旗与时间格式），双端持久化并联动「导入视频」默认输出语言。 |
| E2E-02 授权与内容隔离 | 未登录受拒；未勾选授权不建任务；USER/ADMIN 跨用户读取笔记、字幕、导出及删除均 404 拒绝；实时角色变更阻断在途读取。 |
| E2E-03 输入与媒体校验 | 本地 MP4/MOV（2 GB/2 小时，H.264 + AAC/MP3/无音轨）与 Bilibili（字幕优先 / ≤64 MiB AAC / ≤256 MiB 结合画面 MP4）实际属性与可解码性校验，拒绝伪装/损坏/超限输入，无静默截断。 |
| E2E-04 扣额与自然恢复 | 上传/排队不扣、开始处理扣 1 次；普通用户余额上限 1 且 6 小时恢复，零余额维持计时；退款不重置恢复计时。 |
| E2E-05 退款与取消竞态 | 用户错误/主动取消不退，内部/模型外部/未知错误幂等退款；排队取消转 `CANCELLED`、处理中取消终止生产且不退、已成功保留 `SUCCEEDED`。 |
| E2E-06 重试窗口与冷却 | 首次不计；滚动 5 分钟前 4 次立即可重试，第 5 次触发冷却；累计 20 次上限；1/5/15/30 分钟冷却阶梯；重复同键请求不重复计数。 |
| E2E-07 队列、五态与时间 | `(submitted_at, user_id, task_id)` FIFO 与仅限活动任务/额度受阻的有限越过；五态展示（Queued/Processing/Completed/Failed/Cancelled），无 ETA/弹窗；UTC 存储。 |
| E2E-08 笔记净化、偏好与导出 | `2.0` 单语纯 Markdown（4 种风格 + ≤500 字补充要求）、HTML/危险链接净化、纯阅读无播放器/章节展示、折叠原语种字幕、「复制全文」仅复制正文、`.md` 导出含元信息头不含字幕；`finish_reason=length` 归类 `output_truncated` 退款禁导。 |
| E2E-09 管理员元数据与反馈 | `GET /admin/tasks` 白名单无内容（含本人）、完整 UUID 精确与字面包含搜索、清空复位、2s 查询超时与独立限速；配置合法 `SUPPORT_EMAIL` 时页脚展示无令牌链接；`retired_routes` 返回 `410`。 |
| E2E-10 清理、删档与外部副本 | 30 天到期清理与 90 天脱敏审计；所有者删除立即隐身拒读，独立 `deletion_control` 与 Linux `flock`（FD 继承、父死子活、N>=2 删 A 保 B）逐项核验后标记完成；四态退避、持续告警、`status`/`health`/`retry` 维护入口、无内容备份与防复活。 |
| E2E-11 统一证据管线（Qwen / DeepSeek） | 模型与偏好提交固定；本地抽取 ≤12 帧与 16 kHz AAC 经千问临时 OSS 上传提交异步 ASR；无音轨/近数字静音/无词时回退纯画面附无语音说明并兜底内嵌字幕；最终步开启思考 SSE 输出单语笔记、多批视觉提取关闭思考输出 `visual_facts`；大请求体写超时动态放宽；断流/超时/取消/失租不发布部分结果且不重发。 |
| E2E-12 Bilibili 网络与安全边界 | 仅允许 HTTPS BV 播放页（单 P）；无网络 `yt-dlp` 容器 + 独立出站服务仅放行 `www.bilibili.com`/`api.bilibili.com`/`*.bilivideo.com`/`*.bilivideo.cn` 443 端口且校验证公网 IP；自动提升合规 443 `backupUrl`；URL 凭据/参数不进日志与模型请求。 |

## 2. 本机部署与门禁回归

- **迁移与最小权限**：新空库按序应用 `001`～`018` 迁移（`001`～`017` 保持原有校验与字节不变）；隔离 `init`、非 superuser `maintenance` 与无 DDL/切角色/开关门权限的 `runtime` 身份。
- **维护门禁与容器隔离**：默认 `CLOSED` 并跨重启保持，失信 fail-closed；`CLOSED` 时 `/api/health/live` 返回 `200`、`/api/health/ready` 及业务接口返回 `503`；`maintenance open` 后恢复。Web 仅绑定 IPv4 回环端口，应用服务以 UID `10001` 运行；隔离验收资源按项目标签完整回收。

## 3. 自动化与验证入口

| 检查项 | 执行命令与范围 |
| --- | --- |
| 后端单元测试（核心非容器夹具） | 在 `backend/` 或测试容器（`backend/Dockerfile --target test`）连接隔离 PostgreSQL 17 运行 `python -m pytest -q --ignore=tests/test_bilibili_downloader.py ... -p no:cacheprovider`；其中 `test_cr_cleanup_*`、`test_cr_migrations.py`、`test_cr_roles.py`、`test_cr_support_schema.py` 需对应 WP02/WP04 隔离数据库环境。 |
| Bilibili 下载器单元测试 | 在下载器容器内运行 `python -m unittest -v /opt/bilibili/test_bilibili_downloader.py`（`--network none`）。 |
| 前端构建与 UI 冒烟 | 在 `frontend/` 安装依赖后运行 `npm run test:ui`（`tsc --noEmit`、`vite build`、`tests/ui-smoke.mjs`、`tests/import-wait-smoke.mjs`）。 |
| 源码隔离端到端 | 在仓库根目录运行 `py -3.11 backend/tools/verify_source_build.py`（可选 `--deepseek`），使用合成临时音频上传与模拟模型服务验证隔离 API/Worker/Web 完整流程与资源回收。 |

> 自动回归均使用合成账号、合成媒体与模型替身；付费真实模型验证仅在单独授权下于一次性隔离环境中执行。

## 实测验证记录

| 验证项 | 实测结果与范围 |
| --- | --- |
| Qwen 与 DeepSeek 对齐自动化回归 | 隔离测试容器（`backend/Dockerfile --target test` + 临时 PostgreSQL 17 容器）执行 20 个后端测试文件共 **`360 passed, 38 subtests passed`**；随后在修复大摘要写超时、`ImportForm` 重置「结合画面」与下载器 `backupUrl` 提升后，复测 `test_deepseek_adapter.py` + `test_qwen_adapter.py` **`33 passed, 38 subtests passed`**，下载器镜像 `vsa-stage-c-014-downloader:fix-20261202` 内执行 `test_bilibili_downloader.py` **`9 passed`**；前端 `npm run build`、`ui-smoke.mjs` 与 `import-wait-smoke.mjs`（Mock API + Chrome 无头浏览器）全部通过。 |
| 隔离真实 `qwen3.8-omni-flash` 冒烟 | 一次性隔离容器（6 秒合成 H.264+AAC MP4）：验证 `upload_audio` + `qwen-audio-3.1-asr-flash-filetrans` ASR（`ASR_SUBMITTING`→`ASR_WAITING`→`ASR_COMPLETE`）、`enable_thinking=True` 纯画面笔记（`request_id=chatcmpl-e29a2c15-2961-991e-a926-470bfce897e8`，`in=793/out=503`）、`visual_facts_only=True`（`enable_thinking=False` + `json_object`，`request_id=chatcmpl-ceadb334-fc4d-9e96-9cd0-60f32dc508fe`，`in=470/out=47`，1 条事实通过校验）及含文稿与画面的笔记生成（`request_id=chatcmpl-d299b9dd-4e96-9a6a-8365-52099270aa7f`，`in=808/out=357`）。 |
| 正式实例 `vsa-local` 当前上线状态 | 已完成统一单文件 Compose 迁移（根目录 `docker-compose.yml` + 仓库外 `vsa-local.env` / `vsa-local.volumes.yaml`，零多层叠加），按 `CLOSED`→重建容器并校验 `bootstrap` 保持 `CLOSED`（`live=200`/`ready=503`）→`OPEN` 流程切换至 `vsa-main-c120-api:unified-compose-20261212`（`sha256:1a145f1d…`，`api` 与 `worker` 共用）与 `vsa-main-c120-web:unified-compose-20261212`（`sha256:6778efc8…`，`web_proxy.py`）；`bilibili-downloader`/`bilibili-egress` 保持 `fix-20261202`，`db`/`object-store` 原有 8 个持久卷零迁移保留（`users=9`、`tasks=38` 一致），DB 迁移 `001`～`018`，`ready=200`、`config/public=200`（含 `support_email`、Qwen/DeepSeek 与 Bilibili）、`/api/auth/accounts=200`、静态首页 `200`、`cleanup_ops health` 正常（`healthy=true`）且 `api` 无 `DASHSCOPE_API_KEY`。 |
| 桌面端 SaaS UI 重设计及任务搜索/按需轮询回归（2026-12-04） | `frontend/` 执行 `npm run build`（`tsc --noEmit` + `vite build`）、`tests/ui-smoke.mjs`（21 项检查，含视频名 300ms 防抖搜索、清空复位、迟到响应拦截及终态零轮询）与 `tests/import-wait-smoke.mjs`（Mock API + Chrome 无头浏览器）全部通过；后端修改已通过 `py_compile` 语法检查、镜像导入校验与补充 `test_list_tasks_filename_search_literal_pagination_and_isolation` 单测（跳过隔离 PG 17 `pytest`）。桌面端视口截图已归档于 `docs/archive/ui-redesign-desktop/`；未运行真实模型测试及 `verify_source_build.py`。 |
| SaaS 账户菜单、设置弹窗与主题切换回归（2026-12-10） | 隔离测试容器（`vsa-saas-account-test:tmp` + 临时 PostgreSQL 17 容器 `postgres:17-alpine`）执行 `tests/test_auth.py`、`tests/test_account.py`、`tests/test_tasks.py` 与 `tests/test_migrations.py` 共 **`62 passed`**（覆盖迁移 `017` 回填/触发器、注册自动登录及默认用户名、改用户名/邮箱/密码/主题与验密硬删账户全表及存储清理）；前端 `npm run build`、`tests/ui-smoke.mjs`（24 项检查，Mock API + Chrome 无头浏览器）与 `tests/import-wait-smoke.mjs` 全部通过；临时测试容器、网络与镜像已清理。随后已获准完成正式库 `017` 迁移与 `vsa-local` `api`/`web` 升级上线。 |
| 多账户并发登录与一键切换回归（2026-12-10） | 隔离测试容器（`vsa-saas-account-test:tmp` + 临时 PostgreSQL 17 容器 `postgres:17-alpine`）执行 `tests/test_auth.py`、`tests/test_account.py`、`tests/test_tasks.py` 与 `tests/test_migrations.py` 共 **`63 passed`**（新增覆盖 3 账户并发会话、第 4 账户 `409 MAX_ACCOUNTS_REACHED`、免密 `/auth/switch`、单独登出其他账户、访客态切入及删除账户清理 `vsa_accounts`）；前端 `npm run build`、`tests/ui-smoke.mjs`（25 项检查，Mock API + Chrome 无头浏览器）与 `tests/import-wait-smoke.mjs` 全部通过；临时测试容器、网络与镜像已清理，随后已获准上线至正式实例 `vsa-local`。 |
| 应用语言设置、体验分组与 `018` 迁移回归（2026-12-11） | 宿主机虚拟环境（`pytest 9.2.0` + 临时隔离 PostgreSQL 17 容器 `postgres:17-alpine`）执行本次改动相关的 `tests/test_auth.py`、`tests/test_account.py` 与 `tests/test_migrations.py` 共 **`27 passed`**（覆盖迁移 `018`、`language_preference` 注册继承、`/account/preferences` 单独/联合更新与 422 校验及跨 `/auth/me`、`/auth/accounts`、`/auth/switch` 保持）；前端 `npm run build`、`tests/ui-smoke.mjs`（25 项检查，Mock API + Chrome 无头浏览器，覆盖「体验 / Experience」分组、「语言 / Language」下拉、访客快捷切换与注册继承、输出语言联动及登出保留）与 `tests/import-wait-smoke.mjs` 全部通过；临时测试容器已清理。随后已完成正式库 `018` 迁移与 `vsa-local` `api`/`web` 升级上线。 |
| 首次启动流程简化与一键部署回归（2026-12-12） | Compose 静态校验（`docker-compose.yml` 及 `+ docker-compose.dev.yml`）通过；测试容器（`backend/Dockerfile --target test`）运行 `tests/test_startup_bootstrap.py`、`tests/test_qwen_adapter.py` 与 `tests/test_deepseek_adapter.py` 共 **`37 passed, 38 subtests passed`**；隔离项目 `vsa-startup-test`（端口 `58280`）完成冷启动单命令上线（多阶段前端编译、`bootstrap` 自动应用 `001`～`018` 迁移并自动开启门禁、`api` 不含 `DASHSCOPE_API_KEY`、Bilibili 隔离下载器与 socket 就绪）、离线合成 MP4 注册/上传/`SUCCEEDED`/结果/导出/删除全链路、幂等重启（`status: ready`）、`maintenance close`/`open` 门禁持久保持（`CLOSED` 重启不覆盖、`live=200`/`ready=503`）及 `docker-compose.dev.yml`（端口 `58281`，放行 `http://localhost:5173` 来源）验证。测试容器、卷、网络与临时镜像已全部清理，正式实例 `vsa-local`（`127.0.0.1:18080`）核验保持 `{"status":"ready"}` 未受影响。 |
| 统一编排与 `vsa-local` 原地迁移回归（2026-12-12） | 删除全部历史 `compose.wp07`/`s3-12`/`stage-c` 叠加配置及冗余 Dockerfile，扶正 `deploy/Dockerfile.web`（`web_proxy.py`）、`deploy/bilibili/Dockerfile` 与 `VSA_NEW_INSTANCE` 后，Compose 静态校验（`docker-compose.yml` 及 `+ docker-compose.dev.yml`）通过；测试容器复测 `test_startup_bootstrap.py` + `test_qwen_adapter.py` + `test_deepseek_adapter.py` 共 **`37 passed, 38 subtests passed`** 与 `test_wp07a_gate.py::test_bootstrap_rejects_identical_decoded_secrets` **`1 passed`**；隔离冷启冒烟 `vsa-unified-test`（`58282`）通过并完整回收；随后完成 `vsa-local` 原地切换与 `SUPPORT_EMAIL` 优先级核正（见上行「正式实例 `vsa-local` 当前上线状态」）。 |
| 仍待实测项 | `fix-20261202` + `qwen-align-20261202-r2` 正式上线后的有人声 Bilibili 视频独立音轨导入、结合画面多批 `qwen3.8-omni-flash` 真实端到端导入、`verify_source_build.py`（已迁移至统一 `docker-compose.yml`）完整重跑，以及使用新 `docker-compose.yml` 填入真实 `DASHSCOPE_API_KEY` 的新实例付费端到端调用尚未执行。 |
