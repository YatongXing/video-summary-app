# 本机部署与运维

正式实例 `vsa-local` 运行 Stage C 015（字幕展示与时间顺序详解摘要叠加包 `subtitles-015-20261201`），数据库账本为 `001`～`015`。默认模型为 `Qwen3.8-Omni-Flash`，可选 `DeepSeek-V4.1-Flash`。部署使用 Docker Desktop 的 `desktop-linux` 上下文，Web 仅绑定回环地址 `127.0.0.1:<WP07_HTTP_PORT>`（模板默认 `58080`，`vsa-local` 当前对外访问地址以实例实际端口绑定为准），API、Worker、PostgreSQL 和 RustFS 通过 Docker 私网通信。实测结果及待验收边界见[实测验证记录](../docs/E2E_TEST_PLAN.md#实测验证记录)。

首次在自己的电脑创建实例，请按[从这里开始](../docs/GETTING_STARTED.md)选择源码或 Docker 路线。

## Stage C 014 正式运维

使用正式容器 Compose 标签、已核验的交付包 `manifest.json` 和仓库外私密配置确认项目、文件顺序、镜像和卷。正式交付配方依次为 `compose.wp07.yaml`、`compose.s3-12.yaml`、`compose.stage-c.yaml` 和 `compose.release.yaml`。Compose 显式指定 `--context desktop-linux`、项目 `vsa-local` 及获准的 `--env-file`，用 `COMPOSE_DISABLE_ENV_FILE=1` 禁用隐式 `.env`。仅无输出校验或在进程内核对渲染，避免记录插值后的私密配置。正式配置显式保存 `BILIBILI_IMPORT_ENABLED=true`。

**模型凭据、参数与处置边界。** 模型凭据（`DASHSCOPE_API_KEY`）仅传给 Worker，`SUPPORT_EMAIL`（`VSA_S312_SUPPORT_EMAIL`）与 `DEEPSEEK_ENABLED`（`VSA_S312_DEEPSEEK_ENABLED`）按 `compose.s3-12.yaml` 注入，维护身份留在独立维护服务。`SUPPORT_EMAIL` 留空时隐藏页脚反馈链接，API 仅公开合法邮箱地址。普通 Qwen、Qwen 视觉（`QWEN_VISUAL_CALL_TIMEOUT_SECONDS`）与 DeepSeek（`DEEPSEEK_SUMMARY_TIMEOUT_SECONDS`，接受 1～3600 秒整数，Worker 与 HTTP 读取共用）默认时限分别为 600、300、3600 秒。断流或超时保留 `SUMMARY_SUBMITTING` 未知提交状态，须先按供应商调用记录和用量对账；`MODEL_OUTPUT_TRUNCATED` 表示供应商明确截断，`MODEL_INVALID_RESPONSE` 可用脱敏原因和请求 ID 摘要排查。本地 Qwen 整视频与 DeepSeek 音轨均通过千问平台临时 OSS 上传，临时副本由供应商在 48 小时后自然到期清理，具体参数见[千问临时传输与模型配置指南](../docs/guides/QWEN_OSS.md)。

维护核对 `001`～`015` 账本、独立 journal 和 producer-ready、无待处理导入及未结清外部提交、五个原有数据卷和三个 Stage C 卷。Stage C 两个套接字卷和下载工作卷分别为 `bilibili-api`、`bilibili-egress` 和 `bilibili-work`。下载器无容器网络，出站服务使用专用桥接网，只有 Web 有宿主端口。按[维护门禁与故障恢复](#维护门禁与故障恢复)使用一次性维护服务执行 `status`，正式开放前另行批准并核对私密配置、镜像及控制身份。门禁切换无需运行迁移。

**014 兼容回退。** 同账本回退包仅用于 Bilibili 导入或下载器故障。获准后先验证可信 `CLOSED` 并安全停止应用及下载器、出站和套接字初始化服务，保留 `001`～`014` 账本、数据、独立控制、全部八个卷和原有私网。回退包须兼容 `001`～`014` 账本，禁止回退数据库迁移；省略 Stage C overlay 并确认新 Bilibili 导入关闭。开放前复核既有本地播放、Range、双语 Markdown、Bilibili 双语 Markdown 与原片/Range 拒绝，以及已受理的删除可正常推进。数据库、删除控制或共用 Worker 故障走[维护门禁与故障恢复](#维护门禁与故障恢复)，按故障前滚或另行批准恢复。

## 状态与凭据

~~~powershell
docker --context desktop-linux ps --filter 'label=com.docker.compose.project=vsa-local'
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:58080/api/health/ready
~~~

就绪检查正常为 `200`，维护关闭时业务和就绪请求返回 `503`，`/api/health/live` 仍可用于诊断。

## 交付包与资源保留

交付包的 `README.md` 说明如何启动隔离实例，`manifest.json` 记录镜像、归档和迁移 SHA-256，`verification/` 保存合成验证结果。双版本保留及清理审批按[仓库规则](../AGENTS.md#本机部署资源保留与退役)执行。正式原片、摘要、账号和删除控制按[删除与维护设计](../docs/design/DELETION_OPERATIONS.md)管理。维护时以验证过的项目、Compose 配方和仓库外私密配置为准。

## 首次创建与开放

现有正式 014 实例见[Stage C 014 正式运维](#stage-c-014-正式运维)。以下步骤用于另行获准的全新 Stage C 实例。

1. 确认新项目名、空闲 IPv4 回环端口、新数据库与私有桶、五个应用命名卷、三个 Stage C 专用卷及部署负责人。以[参数模板](wp07/.env.example)准备仓库外的私密环境文件，初始化、维护和运行密码分别生成。用 `docker compose config --quiet` 预查，限制私密文件访问。
2. 在隔离项目按[测试计划](../docs/E2E_TEST_PLAN.md#本机部署专项回归)复验候选，记录实际 API、Worker、Web、PostgreSQL、RustFS 和下载器镜像 ID 与冻结迁移。核对候选镜像、项目归属和端口，正式验收只用合成素材，真实模型另行配置。
3. 用[基础配方](compose.wp07.yaml)、[模型配置叠加](compose.s3-12.yaml)和 [Stage C 叠加配方](compose.stage-c.yaml)启动专用 DB 和对象存储并等待就绪。运行 `--profile initialize run --rm --no-deps volume-init`，再运行 `--profile initialize run --rm --no-deps initialize`。确认选定交付包的 `001`～`014` 数据库账本、表 owner、runtime ACL、独立 journal 身份、producer-ready 和 `CLOSED`。失败停在当前阶段并保留资源诊断。
4. 启动非 root API 和 Worker，保持 `CLOSED`。确认 live 可诊断，ready 和业务拒绝。获准后发布 Web 到 `127.0.0.1`，复核绑定和项目身份，再由维护通道执行 `open`。通过合成账户验证本人读取、元数据隔离、上传、双语导出、Range/seek 和删除，走正常删除清退测试素材。
5. 移交实际镜像、迁移指纹、门禁状态、DB/schema/桶、全部八个卷及责任人。批准后的正式配置和运行数据单独保管。

在仓库根目录为本次获准的目标指定 Compose 参数。后续命令统一在该项目下执行。

~~~powershell
$VsaCompose = @('--context', 'desktop-linux', 'compose',
    '--project-name', '<获准项目名>', '--env-file', '<仓库外的私密参数文件>',
    '-f', '.\deploy\compose.wp07.yaml', '-f', '.\deploy\compose.s3-12.yaml', '-f', '.\deploy\compose.stage-c.yaml')
& docker @VsaCompose config --quiet
~~~

使用已核验的应用、Web、下载器及依赖镜像。在私密参数中设置 `WP07_APP_IMAGE`、`VSA_S312_WORKER_IMAGE`、`WP07_WEB_IMAGE` 和 `VSA_BILIBILI_IMAGE`，初始显式配置 `BILIBILI_IMPORT_ENABLED=false`。首次启动按顺序执行 `up -d --wait --pull never db object-store`、卷权限和数据库初始化命令。依赖及控制核验通过后，以 `up -d --no-deps --pull never --no-build api worker` 启动应用服务。`CLOSED` 阶段通过 live 检查，不等待业务就绪。获准发布时单独启动 Web，并在开门前验证回环绑定。启用新导入前，以 `up -d --no-build --pull never bilibili-downloader` 启动下载器及其出站、套接字初始化依赖，核对三个 Stage C 服务和专用卷，再持久化导入开关并让 API 重新加载。

## 维护门禁与故障恢复

对既有实例使用其实际 Compose 项目、配方和私密环境文件。受信部署者经独立维护通道执行 `--profile maintenance run --rm --no-deps maintenance python -m app.maintenance status`，按获准范围使用同一入口的 `close` 或 `open`。清理的 `status`、`health`、带版本的 `retry` 见[维护设计](../docs/design/DELETION_OPERATIONS.md)。

故障时置 `CLOSED` 并隔离受影响的 Web。若维护 CLI 因数据库或控制异常无法执行，停止已核实的入口并安全排空 API/Worker，保留正式卷和控制。依赖恢复后检查 journal、部署身份、producer-ready、失败任务、未完成 I/O 和清理定位。控制失信保持关闭。获准恢复先隔离重放删除并撤销旧会话，再开放。只回退到与迁移、所有者权限和独立控制兼容的已验证镜像，迁移失败按已提交登记前滚。停止实例时保留卷，禁止 `down --volumes`。

[千问临时传输与模型配置指南](../docs/guides/QWEN_OSS.md)

## 发布与升级演练

以下流程用于独立演练。正式迁移和切换分别审批。

1. **构建镜像与校验指纹。** 核对 `001`～`014` SQL 和关键运行模块 SHA-256（见[迁移及关键模块指纹](../docs/baseline/stage-c-014-fingerprints.json)）。Worker 基础镜像须提供 FFmpeg、FFprobe 和 DejaVu Sans。用锁定的 npm 依赖构建 `frontend/dist`。下载官方 yt-dlp wheel，按 `deploy/bilibili/requirements.txt` 校验，并与 API 依赖 wheel 放入仅构建使用的目录。构建用 `docker build --network none --build-context wheels=<wheel目录>`。API 和 Worker 用 `deploy/Dockerfile.stage-c-app` 和 `VSA_APP_BASE`。下载器用 `deploy/bilibili/Dockerfile` 和 `VSA_BILIBILI_BASE`。两种配方均使用 `--build-context app=backend/app`。Web 用 `deploy/Dockerfile.stage-c-web` 和 `VSA_WEB_BASE`。
2. **隔离网络与服务装配。** 叠加 `compose.wp07.yaml`、`compose.s3-12.yaml` 及 `compose.stage-c.yaml`，指定候选 API、Worker、Web 和 `VSA_BILIBILI_IMAGE`。在专用项目解析配置后用 `--no-build --pull never`。独立出站服务只给下载器提供受限出口，下载器无容器网络。只有启用 `compose.stage-c.yaml` 且 `BILIBILI_IMPORT_ENABLED=true` 时开放 Bilibili 导入；可随时设 `BILIBILI_IMPORT_ENABLED=false` 暂停创建。演练使用模拟模型及合成素材，模型默认关闭。
3. **升级迁移校验（012/013/014 → 015）。** 升级前完成活动导入、任务、待清理资产及未知提交对账，关闭维护门禁并停 API、Worker、Web。保留数据库、对象存储和控制卷。用候选维护服务执行 `python -m app.stage_c_upgrade verify`（在进程内以 `MAINTENANCE_DATABASE_URL` 赋值给 `DATABASE_URL`）。`013_bilibili_input.sql` 将允许的输入类型固定为 `LOCAL`/`BILIBILI`；`014_bilibili_evidence.sql` 添加证据类型、可空 JSONB 文稿及约束；`015_task_subtitles.sql` 添加任务级可空 `tasks.subtitles` JSONB 列。账本不符、遗留非受限输入行或在途记录会阻止应用迁移。核对版本后运行一次 `apply`，再用 `verify` 确认 `015`。新空库仍走 `app.deployment initialize`。保持 `CLOSED` 直至核对候选镜像、权限和账本。当前正式实例 `vsa-local` 已于 `2026-12-01` 完成 `015` 迁移、`subtitles-015-20261201` 与下载器 `fix-20261201` 切换（回滚包 `arch-refactor-20261130` 与 `fix-20261129` 镜像保留在本地），并完成单条授权 Bilibili 真实样本（`BV1uP1SzXELB`）端到端核验。
4. **运行约束与同账本回退。** 下载器独立磁盘卷 `bilibili-work` 由 `bilibili-sockets` 初始化权限，启动时独占锁保护暂存回收。核对磁盘预算，并令外层反向代理等待至少 915 秒。轻量 API 时限为 240 秒；视觉导入上限为 256 MiB、900 秒。视觉摘要单次最多 300 秒、总计 1,200 秒，并受适配器及调度分配限制。Worker 的 Qwen 视觉配置 `QWEN_VISUAL_CALL_TIMEOUT_SECONDS` 默认 300 秒，独立于普通 Qwen 摘要配置。记录连接/TLS、发送、响应头、读流和清理，发送状态未明时禁止自动重新请求供应商，详见 [Stage C 容量评估](../docs/design/STAGE_C_LIMITS.md)。演练回退必须保留 `014` 及其数据，使用识别同一账本、能读取既有结果并处理 `014` 资产清理的兼容包，不重写 SQL 账本或恢复旧删除控制；若缺少已验收的兼容包，保持 `CLOSED` 修复后前滚。

### 发布前核对清单

- 用隔离项目验证新建 `014`、停用开关、同账本回退、删除与卷归属，核对实构镜像指纹并保留可用回退包。
- 对照 [E2E 计划](../docs/E2E_TEST_PLAN.md#bilibili-与视觉路径专项回归)与[实测验证记录](../docs/E2E_TEST_PLAN.md#实测验证记录)核对样本覆盖、已知质量限制和待验收容量边界。发布与付费验证另行放行。
