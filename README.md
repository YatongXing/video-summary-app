# Video Summary App

支持多格式本地视频上传（`MP4` / `MOV` / `MKV` / `WebM` / `AVI` / `FLV` / `TS` / `M4V`）及可扩展的远程链接异步导入（当前内置 **Bilibili** 与 **YouTube**，可插拔扩展其他平台），由无状态 API + 并发 PostgreSQL Worker 生成结构化单语纯 Markdown 笔记。

## 架构亮点

- **完全无状态 & 精简部署**：包含 `db`（PostgreSQL 17）、`object-store`（任意 S3 兼容存储，默认 RustFS）、`api`（FastAPI）、`pot-provider`（YouTube BotGuard PO Token sidecar，开箱即用）、`worker`（多槽并发 + 并行音画提取与视觉分批调用 + 内置 Deno 运行时）、`web`（Nginx 静态托管 + gzip + 流式上传反代）6 个服务，API 与 Worker 间零共享磁盘卷。
- **模块化后端分层**（`backend/app/`）：
  - `core/`：12-factor 统一配置、连接池、迁移器、通用 S3 客户端、API Key 加密（`secrets.py`）、统一错误与安全工具
  - `media/`：多格式安全白名单、极速 `ffprobe` 校验、单次 FFmpeg 抽帧/拼图/音频统一管线
  - `sources/`：可插拔 `SourceProvider` 注册表 + SSRF 防护 URL/IP 校验（内置 `bilibili.py`、`youtube.py`）
  - `ai/`：模型与 ASR 协议及注册表、OpenAI 兼容适配器（视频 `/chat/completions` 与 ASR `/audio/transcriptions` 长音频自动切片）、并发视觉批处理、Markdown 契约校验
  - `services/`：认证/多账号、账户、动态模型供应商管理（`model_provider_service.py`）、配额、导入、任务、结果与纯 DB+S3 清理服务
  - `worker/`：基于 `FOR UPDATE SKIP LOCKED` 的并发队列、按任务动态解析模型适配器与并行执行管线
  - `api/`：薄 HTTP 路由层（`/inputs/upload`、`/inputs/url`、`/models`、`/tasks`、`/auth`、`/account`、`/admin`、`/config/public`、`/health`）
- **模块化前端**（`frontend/src/`）：React 19 + TypeScript + Vite，按 `types/`、`api/`、`i18n/`、`styles/`、`hooks/`、`utils/`、`components/` 组织，提供独立全页左右双栏「模型管理」界面，支持 4 套主题与中英文界面。

## 快速开始

### Docker 一键部署

```bash
cp .env.example .env
docker compose up -d --build
```

访问 `http://localhost:8080`。`DASHSCOPE_API_KEY` 留空即以离线演示模式完整跑通上传、排队、生成笔记与导出流程；填入有效密钥后自动启用真实模型与 ASR 转写。

### 本地开发（前后端热重载）

```bash
cp .env.example .env
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
cd frontend
npm install
npm run dev
```

访问 `http://localhost:5173`（Vite 自动代理 `/api/*` 到 `http://127.0.0.1:8000`）。

## 扩展新视频平台

在 `backend/app/sources/` 下新增实现 `SourceProvider` 协议的模块，并在 `app/sources/registry.py` 中调用 `register_provider(...)` 即可。API 校验、异步入队、Worker 调度与前端平台列表均自动接入。

YouTube 导入可选环境变量：
- `YOUTUBE_IMPORT_ENABLED`（默认 `true`）
- `YOUTUBE_PROXY`（支持 HTTP/SOCKS5；Docker 内连接宿主机代理请使用 `host.docker.internal`）
- `YOUTUBE_COOKIES_FILE`（可选 Netscape `cookies.txt` 路径，支持 `:ro` 只读挂载，Worker 会按任务复制到临时目录使用）
- `YOUTUBE_POT_SERVER_URL`（Compose 默认自动连接 `http://pot-provider:4416`）
