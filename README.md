# Video Summary App

导入本地 MP4/MOV 视频或 Bilibili BV 播放页（支持优先平台字幕、独立音轨或勾选「结合画面」），选择输出语言（中文 / English）、4 种笔记风格（详细解析 / 精简速览 / 教程步骤 / 会议纪要）及可选补充要求，由独立 Worker 调用千问 / DeepSeek 生成结构化单语纯 Markdown 笔记，支持纯阅读浏览、折叠原语种字幕、复制全文与导出 `.md`。

---

## 🐳 使用 Docker 一键部署（推荐）

确保已安装 **Docker** 和 **Docker Compose v2**（[依赖说明](#-依赖说明)）：

### 1. 克隆项目并准备环境变量

```bash
git clone <仓库地址>
cd video-summary-app
cp .env.example .env
```

> Windows PowerShell 可使用：`Copy-Item .env.example .env`。默认留空 `DASHSCOPE_API_KEY` 即以**离线演示模式**启动，完整跑通注册、上传、任务调度与导出；填入 `DASHSCOPE_API_KEY` 后自动启用真实模型（`Qwen3.8-Omni-Flash` 与可选 `DeepSeek-V4.1-Flash`）。

### 2. 启动 Docker Compose

```bash
docker compose up -d --build
```

访问：`http://localhost:8080`（可通过 `.env` 中的 `APP_PORT` 自定义端口；Windows 多上下文环境可使用 `docker --context desktop-linux compose up -d --build`）。

---

## 🚀 本地开发快速开始（前后端热重载）

修改前端或后端源码时，推荐用 Docker 托管 PostgreSQL、RustFS、API（热重载）、Worker 与 Bilibili 隔离下载器，在宿主机运行 Vite 前端开发服务器：

### 1. 克隆仓库并准备环境变量

```bash
git clone <仓库地址>
cd video-summary-app
cp .env.example .env
```

### 2. 启动后端与依赖服务（热重载）

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

### 3. 启动前端（Vite + React）

```bash
cd frontend
npm install
npm run dev
```

访问：`http://localhost:5173`（Vite 会自动将 `/api/*` 代理到本机 `127.0.0.1:8000`）。

---

## ⚙️ 依赖说明

### Docker & Docker Compose（必需）

| 平台 | 安装方式 |
| --- | --- |
| **macOS** | 安装 [Docker Desktop for Mac](https://docs.docker.com/desktop/setup/install/mac-install/)，确认 `docker compose version` 可用。 |
| **Linux** | 安装 [Docker Engine](https://docs.docker.com/engine/install/) 与 `docker-compose-plugin`。 |
| **Windows** | 安装 [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/)（启用 WSL 2 后端与 **Linux 容器**）。 |

### 内置服务与系统依赖（无需宿主机安装）

以下运行环境与工具已全部打包在容器内，**不需要在宿主机单独安装**：

- **PostgreSQL 17** 与 **RustFS 1.0.4**（由 Compose 自动拉起并初始化三角色权限与存储桶）
- **Python 3.11、FFmpeg / FFprobe 与 yt-dlp**（在容器内执行媒体校验、抽帧、音轨压缩与隔离 Bilibili 下载）
- **Node.js 22**（使用 Docker 一键部署时，前端静态产物在多阶段镜像内自动编译，无需宿主机安装 Node）

### Node.js（仅本地前端开发需要）

仅使用「本地开发快速开始」运行 `npm run dev` 或前端测试时，需要在宿主机安装 **Node.js 22.12+**（包含 `npm`）：

```bash
node --version   # >= v22.12.0
```

> 详细的环境自检与排障步骤见 [依赖安装与自检](docs/DEPENDENCIES.md)。

---

## 🔧 环境变量配置

> `DASHSCOPE_API_KEY` 留空即可免密钥以离线演示模式运行全流程；填入有效密钥后，Compose 会自动开启真实推理模型（`DASHSCOPE_API_KEY` 仅注入 `worker` 容器，不暴露给 `api`）。

`.env` 示例：

```dotenv
# 对外回环端口（默认 8080，避免与正式实例 18080 冲突）
APP_PORT=8080

# 填入 DashScope API Key 后自动启用 Qwen3.8-Omni-Flash（留空为离线演示模式）
DASHSCOPE_API_KEY=
DASHSCOPE_BASE_URL=https://maas.qianwenaiapi.com/compatible-mode/v1
QWEN_MODEL=qwen3.8-omni-flash

# 是否开放 DeepSeek-V4.1-Flash（auto=随 API Key 自动启用，true=强制启用，false=关闭）
DEEPSEEK_ENABLED=auto
DEEPSEEK_SUMMARY_TIMEOUT_SECONDS=3600

# 是否启用 Bilibili BV 链接导入（true/false）
BILIBILI_IMPORT_ENABLED=true

# 可选公开反馈邮箱；留空则隐藏页脚链接
SUPPORT_EMAIL=
```

内部数据库三角色（`vsa_init` / `vsa_maint` / `vsa_runtime`）与 RustFS 凭据在 `docker-compose.yml` 中已配置仅限容器私网通信的默认值；如需自定义强密码，可在 `.env` 中覆盖 `VSA_DB_*` 与 `VSA_OBJECT_*`（详见 [`.env.example`](.env.example)）。

---

## 📚 进阶指南、正式运维与文档

- **新手详解与常见问题**：[从这里开始](docs/GETTING_STARTED.md) · [依赖安装与自检](docs/DEPENDENCIES.md) · [千问模型与临时音频配置](docs/guides/QWEN_OSS.md)
- **已有正式实例 `vsa-local` 运维**：[本机部署与运维](deploy/README.md)（严格叠加配置、门禁切换与版本回退）
- **开发者源码隔离端到端验收**：

```powershell
py -3.11 backend/tools/verify_source_build.py
```

- **项目文档**：[文档索引](docs/README.md) · [产品需求](docs/PRD.md) · [架构与安全](docs/ARCHITECTURE.md) · [验收标准](docs/AC.md) · [端到端测试计划](docs/E2E_TEST_PLAN.md)

## 授权说明

本项目目前未指定开源许可证；第三方依赖适用各自许可证。
