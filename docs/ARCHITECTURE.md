# Video Summary App 架构与详细设计

本文描述现行系统架构与安全边界。产品行为见[产品需求](PRD.md)，正式实例与维护入口见[本机部署与运维](../deploy/README.md)。

## 1. 边界和决策状态

| 事项 | 状态 | 依据或处理 |
| --- | --- | --- |
| 模块化应用、持久队列、独立 Worker | 已批准 | [ADR-001](adr/ADR-001-modular-app-queue-worker.md) |
| 因普通用户活动任务或额度受阻时有限越过队首 | 已批准 | [ADR-002](adr/ADR-002-conditional-bypass.md)；原排序键仍有效 |
| 本地 API、数据库、队列、媒体、结果与日志 | 已采用 | 应用保留无内容的软件重建资料，外部副本按 [ADR-005](adr/ADR-005-cr-001-deletion-troubleshooting.md) 核实处置；外部服务用于千问/DeepSeek 推理与千问平台临时 OSS 音轨上传。 |
| Qwen3.8-Omni-Flash（默认）与 DeepSeek-V4.1-Flash | 已部署 | 共用本地抽帧与异步 ASR 证据管线（全时长 SSE），音轨经千问平台临时 OSS（`oss://`）传输，无需自建阿里云私有 OSS 桶。 |
| Python API/Worker、PostgreSQL 17、私有 RustFS 1.0.4 | 已部署 | [ADR-004](adr/ADR-004-approved-mvp-architecture-baseline.md)；正式实例已部署并迁移至 `001`～`018`（`018_user_language_preference.sql`）。 |
| 输入容器为 MP4/MOV；视频 H.264/AVC，音轨若存在为 AAC/MP3 | 现行白名单 | 本地 2 小时 / 2 GB；Bilibili 独立音轨 64 MiB、结合画面 256 MiB。 |
| URL 仅限 HTTPS Bilibili BV 播放页 | 已开放 | 隔离无网络下载器与受限出站白名单，参见 [Bilibili 导入与下载边界](#bilibili-导入与下载边界)。 |

## 2. 运行单元与职责

```mermaid
flowchart LR
  B[React 浏览器页面] --> S[本机 Web 与同源代理]
  S --> A[本地 Python API]
  A --> P[(PostgreSQL：业务状态及持久队列)]
  A --> O[(本地私有对象存储)]
  W[独立 Python Worker] --> P
  W --> O
  W --> M[模型适配器]
  M --> T[千问平台临时 OSS · 音轨上传]
  T --> R[千问异步 ASR]
  R --> M
  M --> D[Qwen / DeepSeek 图文摘要]
  A --> J[(独立无内容删除控制)]
  W --> J
```

API 与 Worker 共享单一后端代码库；`backend/app/` 按单向四层组织，禁止跨层循环依赖或跨模块私有调用：

| 层级 | 模块与职责 |
| --- | --- |
| 1. 基础设施与控制原语层 | `database`（统一连接与 `connect_maintenance` 有界超时）、`object_store` 与 `storage`（私有 S3/RustFS 客户端、版本化拦截与流式上传校验）、`control_plane`（无符号链接 JSON 读取与原子写入控制面）、`rate_limit`（PostgreSQL 事务级 `pg_advisory_xact_lock` 限流）、`task_locks`（稳定 inode `flock` 共享生产锁与独占清理锁、子进程 FD 继承）、`deletion_control`（独立删除意图 journal 与身份核验）、`deployment` 与 `maintenance`（数据库角色核验与维护门禁）。 |
| 2. 纯契约、媒体执行与外部传输层 | `note_prompts`（4 种笔记风格、单语 Markdown 提示词与偏好校验）、`result_contract`（零 I/O `2.0` 单语笔记净化与 `.md` 导出渲染）、`media_exec` 与 `media` / `preprocess` / `bilibili_visual` / `subtitles`（受控 FFmpeg/FFprobe、安全 demuxer 白名单、数字静音判据、音轨压缩、视觉拼图采样与本地内嵌字幕提取）、`bilibili_evidence`（字幕解析与文稿转换）、`qianwen_temp_upload`（千问临时 OSS 音频直传）、`dashscope_transport`（DashScope HTTPS/SSE 有界读取、用量解析、取消/截止时间中断与笔记校验）、`qwen_adapter` / `deepseek_adapter` / `visual_summary` / `model_adapter`（模型推理与异步 ASR 适配）。 |
| 3. 领域编排层 | `ingest`（本地与 Bilibili 流式暂存、笔记偏好校验及入库）、`tasks` 与 `queue`（状态机、额度扣退、重试冷却、FIFO 有限越过领取与租约心跳）、`processing`（Worker 尝试编排：源加载、分段证据准备、适配器调用、校验发布与计量）、`cleanup` 与 `cleanup_ops`（四态物理清理、逐资产核验、90 天脱敏审计与受控维护 CLI）。 |
| 4. 路由与进程入口层 | `main`（ASGI 生命周期与路由装配）、`auth`（注册自动签发会话与继承界面语言、登录、登出、多账户 `vsa_accounts` 并发会话/上限与免密切换及 CSRF）、`account`（用户名、验密改邮箱/密码、主题与界面语言偏好及验密硬删账户）、`task_routes`（个人任务列表及按 `filename` 字面子串搜索、详情、取消与重试）、`results`（所有者 `2.0` Markdown 笔记、折叠字幕与 `.md` 导出）、`admin_routes`（管理员任务元数据分页、字面搜索及 `ANY(%s)` 批量聚合）、`cleanup_routes`（`DELETE /tasks/{task_id}`）、`retired_routes`（非现行关闭路径鉴权后返回 `410`）、`worker`（独立后台消费与清理轮询进程）。 |

前端 `frontend/src/` 提取公共模块 `api.ts`（同源 `/api` 请求与 CSRF 注入）、`accounts.ts`（本地已退出账户列表管理与最大 3 账户约束常量）、`theme.ts`（`system` / `light` / `gray` / `black` 主题解析与 `localStorage` 同步，配合 `index.html` 首屏防闪烁脚本）、`i18n.tsx`（简体中文 / English 界面文案字典、`<html lang>` 与 `localStorage` 同步及 `I18nProvider`）、`format.ts`（模型标识、笔记语言/风格标签、五态标签与时长格式化）与零依赖纯 React 安全 Markdown 组件 `MarkdownNote.tsx`，由 `App.tsx`（访客直达「导入视频」、未登录拦截弹窗与表单状态保留、多账户切换重置与主题/语言同步）、`AppShell.tsx`（桌面端侧边栏应用框架、左下角可折叠多账户弹出菜单、设置入口与访客态独立语言切换按钮）、`AuthModal.tsx`（登录/注册弹窗）、`SettingsModal.tsx`（Master-Detail「账户」+「体验（外观 / 语言）」设置弹窗）、`ImportForm.tsx`（支持「输出语言」默认值随界面语言联动）、`TaskPanel.tsx`（桌面端 CSS Grid 主从布局、300ms 防抖视频名搜索与按需 60 秒轮询）、`ResultPanel.tsx`、`AdminPanel.tsx`（仅手动刷新）、`TaskIdentifier.tsx` 和 `FeedbackFooter.tsx` 复用；界面图标使用 `lucide-react`（MIT），字体沿用中文桌面系统字体栈，不加载外部网络字体。

## 3. 核心数据与状态

PostgreSQL 是账户、会话、任务、额度、尝试、资产、审计及删除作业的权威状态；迁移 ledger 为 `001`～`018`（`015_task_subtitles.sql` 新增 `tasks.subtitles`，`016_note_preferences.sql` 新增 `output_language`、`note_style` 与 `extra_prompt`，`017_user_profile_and_theme.sql` 新增 `users.username` 默认回填触发器与 `users.theme_preference`，`018_user_language_preference.sql` 新增 `users.language_preference` 默认 `'zh'`）。

用户界面仅展示 `Queued`、`Processing`、`Completed`（对应 `SUCCEEDED`）、`Failed`、`Cancelled`。已完成或已取消任务不得被迟到 Worker、取消或模型响应改写；删除栅栏优先于所有新内容生成。任务、资产及普通日志自任务创建起保留 30 天，删除审计自各事件起保留 90 天。

| 内部状态转换 | 触发与不变量 |
| --- | --- |
| 校验通过 → Queued | 记录 UTC 排序键；不扣额度。校验失败不入队。 |
| Queued → Processing | 持久领取、租约代次、活动名额、开始时间与首次扣额在同一权威事务内提交。 |
| Queued → Cancelled | 移出可领取集合；不扣额。 |
| Processing → Completed | 当前租约代次有效、未取消/删除、`2.0` 笔记净化校验通过且结果资产已登记。 |
| Processing → Failed / Cancelled | 记录最终分类；符合退款条件且有未返还扣额才退款；取消不退款。 |
| Failed → Queued | 仅接受符合滚动窗口、冷却和累计上限的重试；同一任务不再次扣额。 |
| 任意非删除状态 → 删除中 → 清理完成 | 先设置删除栅栏及访问拒绝；每项资产逐一验证清理完成后才报告内部完成。 |

## 4. 输入、模型与输出流程

1. API 校验会话与授权，将本地上传或下载器返回的单 P 音视频暂存至工作区并校验容器、编码、时长与可解码性。
2. 存入私有 RustFS 后创建任务；Web 等待确认后显示「导入成功」。
3. Worker 按租约领取任务。`qwen3.8-omni-flash`（`QwenModelAdapter` 继承 `DeepSeekModelAdapter`）与 `deepseek-v4.1-flash` 共用同一本地抽帧/压缩音轨/ASR 与 Bilibili 证据/视觉分批合成管线，均通过千问平台临时上传接口（`GET /api/v1/uploads?action=getPolicy`）仅将压缩后的音轨上传至千问平台临时 OSS 获取 `oss://dashscope-instant/...` URI，执行一次异步 ASR 语音转写后再携带采样关键帧或拼图调用 Chat Completions SSE 接口。
4. 平台临时 OSS 音轨副本由供应商在 48 小时后自然到期清理，删除任务不会即时物理删除平台临时副本。
5. Worker 读取文本流和用量，由 `result_contract` 对单语 Markdown 笔记执行安全净化（剥离多余外层代码块围栏、转义原始 HTML 标签、拦截非 `http/https` 危险链接）并校验后发布 `2.0` 结果；多批视觉合成通过 `visual_facts_only` 提取中间事实并做预算收敛后一次合成最终笔记。字幕写入 `tasks.subtitles`（Bilibili 复用平台字幕或 ASR 转写；本地输入复用 ASR 转写，无声或近静音时兜底提取本地内嵌文本字幕轨）。导出接口渲染「轻量元信息头 + `---` + 净化原生 Markdown 正文」（不含字幕）。摘要等待预算由 `DEEPSEEK_SUMMARY_TIMEOUT_SECONDS` 控制（默认 3600 秒；Bilibili 视觉摘要总预算 1,200 秒、单批最多 300 秒）。原始用户 URL、账号、任务归属和本地路径排除在模型请求之外。

模型凭据从实例私密配置或环境传给 Worker，配置与费用边界见[千问模型与临时音频配置指南](guides/QWEN_OSS.md)。

### 统一证据与推理路径（Qwen 与 DeepSeek）

导入 API 在接收媒体前校验模型与笔记偏好（本地上传使用 `X-Video-Model`、`X-Note-Language`、`X-Note-Style` 与 URL 编码 `X-Note-Extra-Prompt`；Bilibili 使用 `model`、`output_language`、`note_style`、`extra_prompt`）。任务创建事务持久化上述参数，`model_calls` 记录 `deepseek_phase` 与 `asr_provider_task_id`（`QwenModelAdapter` 为 `qwen-evidence-v4` / `qwen-note-v5` / `qwen-first-track-aac-v1`；`DeepSeekModelAdapter` 为 `deepseek-evidence-v4` / `deepseek-note-v5` / `deepseek-first-track-aac-v2`）。

1. **准备证据。** 在任务工作区用 FFmpeg 提取首视频轨最多 12 张 JPEG（每张 ≤ 192 KiB），保留原始 PTS。首音轨压缩为 AAC-LC/M4A（16 kHz 单声道、目标 48 kb/s），按 AAC 帧长分组并仅修正非递增时间戳。
2. **转写或纯画面。** 有可用音轨时经千问临时上传以 `oss://` 及 `X-DashScope-Async`、`X-DashScope-OssResourceResolve` 提交一次 `qwen-audio-3.1-asr-flash-filetrans`，轮询原任务并映射句级时间戳。无音轨、近数字静音（峰值 ≤ −85 dBFS 且 RMS ≤ −95 dBFS）或 ASR 明确无词时使用纯画面（本地输入兜底提取内嵌文本字幕）。
3. **图文笔记。** 多批视觉中间步骤保持轻量 JSON 事实提取（`visual_facts_only=True`，`FACT_MAX_TOKENS=4096`，`enable_thinking=False`）；最终笔记开启思考模式（`enable_thinking=True`）直接流式输出单语纯 Markdown。其中 `qwen3.8-omni-flash` 固定附带 `modalities=['text']`、`enable_search=False`，有图像时附带 `vl_high_resolution_images=True`。Worker 丢弃 `reasoning_content`，仅拼接 `content` 正文。纯画面无语音时在末尾附加对应语言的无可用语音说明。
4. **预算与发布。** 思考和最终回答共享 `max_tokens`（<15 分钟 `32,768`；15～<60 分钟 `49,152`；60～120 分钟 `65,536`；分批事实 `4,096`）。转写限 `512 KiB`、摘要请求与流式正文各限 `4 MiB`、SSE 总数据 `32 MiB`，ASR 时限 `600` 秒、摘要时限 `DEEPSEEK_SUMMARY_TIMEOUT_SECONDS`（默认/上限 `3600` 秒）。连接与 TLS 保持 `8` 秒超时，发送大摘要请求体时按 `min(remaining, max(8.0, 5.0 + len(body)/65536))` 动态放宽写入超时；Worker 与 HTTP 读取共用摘要截止时间，每秒核对取消、门禁与租约。调用结果未知时禁止自动重发；只有供应商明确返回 `finish_reason=length` 才归类为 `MODEL_OUTPUT_TRUNCATED` 并保留合法用量。

## 5. 调度、租约、额度与重试

同一数据库事务内，调度者按 `(submitted_at, user_id, task_id)` 查找最早可运行任务；仅当队首任务因所属普通用户已有活动任务、额度不足或两者同时成立而受阻时，才可有限越过。全局并发可配置，普通用户同时最多 1 个活动任务，管理员无默认优先级。

每个有效领取持有带代次的租约（正式配置为 `30` 秒租约、`2` 秒心跳）；过期后的新领取提高 `lease_generation`，所有写入以当前代次、未取消且未删除作条件检查。

额度由持久事件流水与余额事务控制：队列取消不扣；首次实际开始仅扣一次；处理中取消不退；内部错误、外部服务超时/限流/不可用及未知错误幂等退款且普通用户余额封顶 `1`。已接受的重试受滚动 5 分钟窗口、第 5 次触发冷却、累计 20 次上限及 1/5/15/30 分钟冷却阶梯保护。

## 6. 删除与内容权限边界

删除前验证会话、CSRF 和所有权，由 `deletion_control` 持久化独立删除意图并在权威事务设置删除栅栏、失效租约代次与待处理重试。接受后列表移除并拒绝读取，后台逐项验证 SQL、私有对象、派生文件与工作区清理完成后才标记成功；临时故障退避重试，持续故障产生部署者信号，危险或归属不明操作停止自动删除。详情见[删除、清理与维护设计](design/DELETION_OPERATIONS.md)。

### 内容权限与管理接口

- USER 与 ADMIN 仅经个人入口读取本人笔记、字幕与 `.md` 导出；跨用户一律 404 拒绝。每次读取/导出前在同一有界只读事务核查会话、实时数据库角色、所有权、删除控制及 `identity_ready`（失信拒读 503）。
- 管理元数据页面与 `GET /admin/tasks` 永不返回内容（含本人任务）。白名单仅含任务/用户 ID、状态、时间、错误分类与代码、重试记录、额度和模型调用统计，并对分页结果使用 `WHERE task_id = ANY(%s)` 批量聚合。
- `GET /tasks?filename=...&limit=20&offset=0`：仅查询当前登录用户的未删除任务；`filename` 为空串返回全部，非空按 `strpos(lower(COALESCE(display_filename,'')), ...)` 不区分大小写字面包含匹配（无通配符注入），`offset <= 10000`，查询事务 `2` 秒超时。
- `GET /admin/tasks?task_id=...&limit=20&offset=0`：省略为空串返回全部；标准 UUID 精确匹配；其他任意文本按字面包含匹配；清空自动复位并取消迟到请求；查询事务 `2` 秒超时，每管理员 60 次/60 秒、每来源 300 次/60 秒限速。
- 非现行关闭端点由 `retired_routes` 鉴权及校验 CSRF 后统一返回 `410 Gone`。
- `GET /config/public` 返回 `support_email`、`default_model`、`available_models` 与 `bilibili_import_enabled`，不回显任何凭据。

## 7. 本机部署安全

正式实例 `vsa-local` 与全新一键部署共用根目录唯一权威编排 [docker-compose.yml](../docker-compose.yml)（`vsa-local` 额外通过仓库外私密 `vsa-local.env` 与 `vsa-local.volumes.yaml` 锁定既有持久卷与镜像标签），共同遵守以下隔离边界：Web 仅绑定 IPv4 回环端口，API、Worker、PostgreSQL 17 和 RustFS 在内部私网通信；Web、API、Worker 与 Bilibili 下载器均以非 root UID `10001` 运行，普通服务无 Docker socket；`DASHSCOPE_API_KEY` 仅传给 Worker（API 仅通过布尔标志感知配置状态）；初始化、维护 owner 与 runtime 使用独立数据库凭据。其中一键部署通过幂等 `python -m app.deployment bootstrap` 自动完成新实例建库、迁移与首次开门（并保持既有门禁状态不被重启覆盖）。

严格部署启用维护门禁（`MAINTENANCE_GATE_REQUIRED=true`）：控制异常或 `CLOSED` 时拒绝业务读写与就绪检查（`/api/health/ready` 返回 `503`，`/api/health/live` 保留 `200` 诊断）；仅受信维护 CLI（`app.maintenance close/open`、`app.cleanup_ops health`）可校验数据库 owner 身份并切换门禁或排查 `cleanup_alerts`。

## Bilibili 导入与下载边界

Bilibili 导入使用独立无网络 `yt-dlp` 下载容器与受限出站服务（仅允许 `www.bilibili.com`、`api.bilibili.com` 及 `*.bilivideo.com`/`*.bilivideo.cn` 的 HTTPS 443 端口，DNS 解析后校验证公网 IPv4）；若 B 站 `dash` 主地址指向非 443 端口 MCDN 节点，下载器自动将同轨符合白名单的 443 端口 `backupUrl` 提升为候选流。

| 层级 | 轻量导入（默认） | 勾选「结合画面」 |
| --- | --- | --- |
| 字幕与源媒体 | 字幕清单与正文限 `512 KiB`（首选失效时尝试同语言备选轨）；缺字幕取 ≤`64 MiB` 独立 AAC。 | 先用可用字幕（私有附件保存），缺字幕时执行 ASR；视频轨/合并 MP4 限 `256 MiB`（H.264/AVC，分离 AAC 限 `64 MiB`），最长 2 小时。 |
| 暂存空间预检 | 下载器单作业锁与独立工作卷。 | 下载器至少 `640 MiB`，API 至少 `384 MiB`，Worker 至少 `448 MiB`（含各层 `128 MiB` 余量）。 |
| 同步网关超时 | 下载器 `90s`、含转送 `100s`、API `240s`。 | 下载器 `600s`、含转送 `630s`、API `900s`、Web 兜底 `915s`（远端 socket `10s`，16 MiB 分段读取）。 |
| 抽样与视觉分批 | 不下载视频。 | 通常每 6 秒采样（最多 1,000 点并保留末帧），去重后制成 `1920×1080` 2×2 JPEG 拼图（单张 ≤`192 KiB`，准备总限 `300s`）。Qwen 与 DeepSeek 均每批 ≤`12` 张且请求 ≤`4 MiB`，多批先提取 `visual_facts_only=True`（`4,096` tokens，关闭思考）再预留 `150s` 做单语汇总（总预算 `1,200s`，单次 ≤`300s`；SSE 响应上限 `8 MiB`）。 |
