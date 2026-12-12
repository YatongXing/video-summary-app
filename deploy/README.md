# 本机部署与运维

本机正式实例 `vsa-local` 当前运行 `2.0` 单语纯 Markdown 笔记版本（数据库迁移至 `001`～`018`，含 `018_user_language_preference.sql`），默认模型 `Qwen3.8-Omni-Flash`，常驻可选 `DeepSeek-V4.1-Flash`（两条路径共用抽帧 + 千问临时 OSS 音频异步 ASR 管线），开启 Bilibili 导入。部署基于 Docker Desktop `desktop-linux` 上下文，Web 仅绑定回环地址 `127.0.0.1:18080`。

首次搭建新实例请参考[从这里开始](../docs/GETTING_STARTED.md)；已执行的验证与待测范围见[实测验证记录](../docs/E2E_TEST_PLAN.md#实测验证记录)。

## 正式实例构成与基线

- **Compose 与环境**：显式指定 `--context desktop-linux`、项目 `vsa-local`、`COMPOSE_DISABLE_ENV_FILE=1` 与仓库外私密配置，按顺序加载 `compose.wp07.yaml`、`compose.s3-12.yaml`、`compose.stage-c.yaml` 及发布叠加配置。`DASHSCOPE_API_KEY` 仅传给 Worker；`SUPPORT_EMAIL`（留空则隐藏页脚链接）与 `DEEPSEEK_ENABLED` 注入 API/Worker。
- **当前上线版本**：
  - `api`：`vsa-main-c120-api:startup-refactor-20261212`（`sha256:3f54faa8…`）、`worker`：`vsa-main-c120-worker:startup-refactor-20261212`（`sha256:3509cba5…`）（叠加 `release/startup-refactor-2026-12-12/compose.startup-refactor.yaml`，包含幂等 `app.deployment bootstrap` 与 `auto` 模型模式支持；`vsa-local` 仍保留显式 `qwen` 与维护门禁配置）
  - `web`：`vsa-main-c120-web:lang-018-20261211`（`sha256:c1fd9f55…`）（叠加 `release/lang-018-2026-12-11/compose.lang-018.yaml`，含设置「体验 / Experience」分组与「语言 / Language」全界面中英切换、访客快捷语言切换、注册语言继承、导入输出语言联动与迁移 `018`）
  - `bilibili-downloader` / `bilibili-egress` / `bilibili-sockets`：`vsa-stage-c-014-downloader:fix-20261202`（自动提升合规 443 `backupUrl`）
- **保留回退基线**：
  - `vsa-main-c120-api:lang-018-20261211`（`sha256:e1954463…`）、`vsa-main-c120-web:lang-018-20261211`（`sha256:c1fd9f55…`）及 `multi-account-20261210`（与 `001`～`018` 数据库账本兼容）
  - `vsa-main-c120-worker:qwen-align-20261202-r2` / `notes-016-20261202`
  - `vsa-stage-c-014-downloader:fix-20261202` / `fix-20261201`
  - 仅保留当前正式版本与最近一个可用回滚版本所需镜像及配置，清理历史资源前须先只读盘点引用并确认回滚兼容性。
- **超时与预算边界**：Qwen 与 DeepSeek 共用 `DEEPSEEK_SUMMARY_TIMEOUT_SECONDS`（默认 `3600` 秒，Worker 与 HTTP 读取共用），大摘要请求体按字节放宽写入超时；ASR 时限 `600` 秒；Bilibili 轻量导入 `240` 秒、视觉导入 `900` 秒（Web `915` 秒兜底）、视觉汇总单批 `300` 秒/总计 `1,200` 秒。断流或超时保留 `SUMMARY_SUBMITTING` 未知提交状态，须先对账后再决定重试。具体传输规则见[千问模型与临时音频配置](../docs/guides/QWEN_OSS.md)。
- **持久卷**：保留 5 个应用卷（`postgres-data`、`object-data`、`deletion-control`、`input-staging`、`processing-work`）及 3 个 Bilibili 卷（`bilibili-api`、`bilibili-egress`、`bilibili-work`）。

## 日常状态检查与安全切换

~~~powershell
docker --context desktop-linux ps --filter 'label=com.docker.compose.project=vsa-local'
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:18080/api/health/ready
~~~

就绪检查正常为 `200`；维护关闭时业务与 `/api/health/ready` 返回 `503`，`/api/health/live` 保持 `200`。

切换或升级镜像的标准顺序：
1. 确认无活动导入、活动任务与未结清提交。
2. 通过一次性维护服务关闭门禁：`--profile maintenance run --rm --no-deps --pull never maintenance python -m app.maintenance close`。
3. 仅重建受影响的服务容器（例如 `up -d --no-deps --pull never --no-build api worker web`），保留数据库、对象存储与全部命名卷；验证关门态 `live=200`、`ready=503`。
4. 确认新容器健康后开门：`maintenance python -m app.maintenance open`，随后核验 `/api/health/ready` 返回 `200` 与 `/api/config/public` 返回 `200`。

## 维护门禁、清理诊断与故障恢复

- 受信维护入口仅通过一次性 `maintenance` 服务运行，禁止将维护或初始化凭据挂载至 API/Worker：
  - `python -m app.maintenance status|close|open`：核对部署身份并切换严格门禁。
  - `python -m app.cleanup_ops status|health|retry`：只读巡检清理作业队列、检查 `cleanup_alerts` 持续告警与活性，并在核实存储恢复后受控重排阻塞作业（细节见[删除、清理与维护设计](../docs/design/DELETION_OPERATIONS.md)）。
- 故障或回退时：先置 `CLOSED` 停止外部入口，排空在途处理并保留全部持久卷（**禁止 `down --volumes`**）。可回退至与当前 `001`～`018` 账本及独立删除控制兼容的镜像（`018` 为 `language_preference` 提供默认值 `'zh'`，`017` 包含 `BEFORE INSERT` 默认用户名触发器，向后兼容 `multi-account-20261210` 与 `saas-account-017-20261210`）；任何获准恢复必须在恢复后重放删除控制并撤销旧会话。
