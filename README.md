# Video Summary App

支持多格式本地视频上传（`MP4` / `MOV` / `MKV` / `WebM` / `AVI` / `FLV` / `TS` / `M4V`）及可扩展的远程链接异步导入（内置 **Bilibili** 与 **YouTube**），由无状态 FastAPI API + 并发 PostgreSQL Worker 生成结构化单语纯 Markdown 笔记。

> **文档导航**：[依赖安装与自检](docs/DEPENDENCIES.md) · [从这里开始（完整部署与运维指南）](docs/GETTING_STARTED.md)

## 架构亮点

- **无状态精简部署**：包含 `db`（PostgreSQL 17）、`object-store`（任意 S3 兼容存储，默认 RustFS）、`api`（FastAPI）、`pot-provider`（YouTube BotGuard PO Token sidecar）、`worker`（多槽并发 + 内置 Deno 运行时）、`web`（`nginxinc/nginx-unprivileged:1.27-alpine` 静态托管 + 流式反代）6 个服务，共享单一容器网络，API 与 Worker 间零共享磁盘卷。
- **零内置硬编码模型管理**：所有视频处理与 ASR 模型供应商均在前端「模型管理」页面动态配置并测试连通后启用。支持**全局共享**（管理员维护，普通用户可按需启停）与**个人私有**（用户间完全隔离，API Key 使用 `cryptography` Fernet 加密存储）两种作用域。
- **统一音画处理管线**：
  - 本地与远程视频默认优先使用字幕或语音转写，勾选「结合画面」后统一走 2×2 带时间戳拼图 + 自适应分批管线（受 `VISUAL_MAX_SAMPLES` 与 `VISUAL_MAX_BATCHES` 上限保护）。
  - AI 与 ASR HTTP 传输层统一基于 `httpx`，宽松兼容主流 OpenAI 兼容服务（包括带 `/` 的模型 ID 与流式无 `usage` 响应）。
- **模块化分层**：
  - `backend/app/`：`core/`（配置、DB、迁移、S3、Fernet 加密、安全）、`media/`（单次 `ffprobe` 探测与拼图/音频管线）、`sources/`（可插拔平台 + 共享分块下载器）、`ai/`（`httpx` 传输、OpenAI 兼容模型/ASR、DashScope FileTrans ASR、分批视觉汇总）、`services/`（单会话认证、配额、模型供应商 CRUD/探针/工厂、导入、任务、结果、清理）、`worker/`、`api/`、`cli.py`（管理员运维 CLI）。
  - `frontend/src/`：React 19 + TypeScript + Vite + `react-markdown` + `remark-gfm`，拆分为 `hooks/`、`api/`、`types/`、`utils/`、`i18n/`、`styles/` 与模块化 `components/`（`models/`、`import/`、`settings/`）。

## 快速开始

### 1. Docker 一键部署

```bash
cp .env.example .env
docker compose up -d --build
```

访问 `http://localhost:8080` 并注册首个账户。

### 2. 提升管理员与配置模型

所有新注册用户默认均为普通用户（`USER`）。可通过 CLI 提升管理员：

```bash
docker compose exec api python -m app.cli promote-admin your@email.com
```

登录后进入左侧 **模型管理**，添加**全局共享**（仅管理员）或**个人私有**的视频处理模型供应商（及可选 ASR 语音转写供应商），填写 API 地址与 API Key，点击「测试连通性」通过后即可创建任务。

### 3. 本地开发（前后端热重载）

```bash
cp .env.example .env
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
cd frontend
npm install
npm run dev
```

访问 `http://localhost:5173`（Vite 自动代理 `/api/*` 到 `http://127.0.0.1:8000`）。

## 管理员 CLI

```bash
docker compose exec api python -m app.cli promote-admin user@example.com
docker compose exec api python -m app.cli demote-admin user@example.com
docker compose exec api python -m app.cli list-admins
```

## 升级说明

`v2.2.0` 起已将数据库迁移整合为单一基线 `001_initial_schema.sql`（不兼容 `v2.1.x` 及更早版本的数据库卷），请执行 `docker compose down -v && docker compose up -d --build` 全新初始化，并按上文 CLI 命令重新提权管理员与配置模型供应商。完整部署与生产检查清单见 [从这里开始](docs/GETTING_STARTED.md)。

## 扩展新视频平台

在 `backend/app/sources/` 下新增实现 `SourceProvider` 协议的模块（可复用 `downloader.py` 的分块下载与 FFmpeg 封装），并在 `app/sources/registry.py` 中调用 `register_provider(...)` 即可。

YouTube 导入可选环境变量：
- `YOUTUBE_IMPORT_ENABLED`（默认 `true`）
- `YOUTUBE_PROXY`（支持 HTTP/SOCKS5；Docker 内连接宿主机代理请使用 `host.docker.internal`）
- `YOUTUBE_COOKIES_FILE`（可选 Netscape `cookies.txt` 路径，支持 `:ro` 只读挂载）
- `YOUTUBE_POT_SERVER_URL`（Compose 默认自动连接 `http://pot-provider:4416`）
