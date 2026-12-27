# 依赖安装与自检

以下步骤适用于 **Windows / macOS / Linux**。一键部署只需安装 Docker 与浏览器；只有修改前端源码或运行本地测试时，才需要额外的本机工具。

| 工具 | Docker 一键部署 | 本地开发（前端热重载） | 用途 |
| --- | --- | --- | --- |
| Docker & Compose v2 | 必需 | 必需 | 构建镜像并运行 6 个服务：Web（Nginx）、API、Worker、`pot-provider`、PostgreSQL 17 与 RustFS。 |
| 现代浏览器 | 必需 | 必需 | 访问应用页面。 |
| Node.js 22.12+（含 npm） | 不需要（容器内自动编译） | 必需 | 运行 `npm run dev` 热重载及 `npm run build`（Windows PowerShell 请使用 `npm.cmd`）。 |
| Git | 克隆仓库时需要 | 克隆仓库时需要 | 获取源码。 |

---

## 1. Docker 与 Compose v2 自检

```powershell
# Windows (PowerShell)
docker info --format '{{.OSType}}'
docker compose version
```

```bash
# macOS / Linux
docker info --format '{{.OSType}}'
docker compose version
```

---

## 2. 本地测试与构建

### 前端类型检查与构建

```bash
cd frontend
npm install
npm run build
```

### 后端单元测试（Docker 内运行）

```bash
docker build -f backend/Dockerfile --target test -t vsa-backend-test ./backend
docker run --rm vsa-backend-test python -m pytest -v -o cache_dir=/tmp/pytest_cache
```

---

## 3. 容器内关键依赖

| 依赖 | 说明 |
| --- | --- |
| **PostgreSQL 17、RustFS 1.0.4** | 由 `docker-compose.yml` 自动拉起并自动迁移与建桶。 |
| **httpx、cryptography** | 后端统一使用 `httpx` 发起 AI/ASR 请求，使用 `cryptography` Fernet 加密存储 API Key。 |
| **react-markdown + remark-gfm** | 前端安全的 GFM Markdown 渲染器。 |
| **FFmpeg / FFprobe、Deno、yt-dlp** | 后端镜像内置，用于单次探测、2×2 拼图、音频提取及远程视频抓取。 |
| **nginxinc/nginx-unprivileged:1.27-alpine** | 前端轻量非特权 Nginx 运行镜像。 |

准备好后，请前往 [README](../README.md) 或 [从这里开始](GETTING_STARTED.md)。
