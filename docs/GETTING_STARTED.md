# 从这里开始

本指南说明根目录 `docker-compose.yml` 一键部署背后的初始化机制、首启验证、离线/真实模型切换、日常停启与排障方法。快速命令见 [README](../README.md)；已有正式实例 `vsa-local` 的严格运维与版本升级见 [本机部署与运维](../deploy/README.md)。

---

## 1. 一键启动内部发生了什么

执行 `docker compose up -d --build` 后，Compose 会按依赖顺序自动完成以下工作（与严格生产部署保持相同的三角色数据库隔离、独立删除控制与维护门禁）：

1. **多阶段构建**：`web` 通过 [Dockerfile.web-standalone](../deploy/Dockerfile.web-standalone) 在容器内用 Node 22 编译前端静态产物，再交给 UID `10001` 的轻量 Python 同源代理服务；`bilibili-*` 通过 [Dockerfile.bilibili-standalone](../deploy/Dockerfile.bilibili-standalone) 构建无网络隔离下载器与受限出站服务。
2. **基础设施就绪**：拉起 `db`（PostgreSQL 17）与 `object-store`（RustFS 1.0.4）并等待健康检查通过。
3. **幂等初始化（`bootstrap`）**：
   - 首次启动空实例时，自动创建 RustFS 存储桶、创建 `vsa_maint` 与无特权 `vsa_runtime` 角色、按序应用全部 SQL 迁移、初始化独立 `deletion_control` 身份，并将维护门禁设为 `OPEN`。
   - 后续重启时，自动校验身份一致性、按需补齐新迁移、**保持现有维护门禁状态不变**（不会覆盖运维手动关闭的 `CLOSED` 状态）。
4. **启动业务服务**：`api`、`worker` 与 `web` 就绪，仅绑定 `127.0.0.1:${APP_PORT:-8080}`（默认 `http://localhost:8080`）。

> 若你在 Windows 同时维护了 `vsa-local` 或多 Docker 上下文，请在下列命令的 `docker` 后加上 `--context desktop-linux`。

---

## 2. 首次启动验证（离线演示模式）

1. 确认 `.env` 已从 `.env.example` 复制（默认 `DASHSCOPE_API_KEY` 留空，自动运行离线演示模式，不产生模型费用）。
2. 启动后执行健康检查（应返回 `{"status":"ready"}`）：

```bash
curl -fsS http://127.0.0.1:8080/api/health/ready
```

3. 打开浏览器访问 `http://localhost:8080/`，注册并登录。
4. 可用容器内置 `ffmpeg` 在临时目录生成 3 秒合成测试视频验证上传、离线摘要与导出：

```bash
# macOS / Linux
docker compose exec -T worker ffmpeg -n -v error \
  -f lavfi -i color=c=blue:s=320x180:r=15:d=3 \
  -f lavfi -i sine=frequency=440:duration=3 \
  -c:v libx264 -pix_fmt yuv420p -c:a aac -shortest -f mp4 -movflags frag_keyframe+empty_moov - > sample.mp4
```

```powershell
# Windows PowerShell（使用容器生成到当前目录）
docker run --rm --mount "type=bind,source=${PWD},target=/out" --entrypoint ffmpeg video-summary-app-backend:local `
  -n -v error -f lavfi -i color=c=blue:s=320x180:r=15:d=3 -f lavfi -i sine=frequency=440:duration=3 `
  -c:v libx264 -pix_fmt yuv420p -c:a aac -shortest /out/sample.mp4
```

5. 上传 `sample.mp4`（或提交合法 HTTPS Bilibili BV 播放页链接），等待任务变为 `Completed`，即可查看 Markdown 笔记、展开底部折叠字幕、复制全文或导出 `.md`。

---

## 3. 启用真实模型（Qwen / DeepSeek）

无需修改 Compose 文件，只需编辑根目录 `.env` 并填入按量计费的 `DASHSCOPE_API_KEY`（详见 [千问模型与临时音频配置](guides/QWEN_OSS.md)）：

```dotenv
DASHSCOPE_API_KEY=sk-your-key
DEEPSEEK_ENABLED=auto
```

然后重建受影响容器使其生效（`DASHSCOPE_API_KEY` 仅传入 `worker` 容器，`api` 仅感知是否已配置）：

```bash
docker compose up -d
curl -fsS http://127.0.0.1:8080/api/config/public
```

返回的 `available_models` 将包含 `["qwen3.8-omni-flash", "deepseek-v4.1-flash"]`。若想仅开放 Qwen，请将 `DEEPSEEK_ENABLED=false`。

---

## 4. 本地开发模式（前后端双热重载）

本地修改代码时，叠加 [docker-compose.dev.yml](../docker-compose.dev.yml)：

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
cd frontend
npm install
npm run dev
```

- 前端热重载地址：`http://localhost:5173`（通过 Vite 代理将 `/api/*` 转发至 `127.0.0.1:${DEV_API_PORT:-8000}`）。
- 后端 `api` 挂载了 `./backend/app` 并启用 `uvicorn --reload`，修改 Python 代码后自动重载；修改 `worker` 逻辑后可执行 `docker compose -f docker-compose.yml -f docker-compose.dev.yml restart worker`。

---

## 5. 停止、维护门禁与排障

```bash
# 停止服务（保留数据库、对象存储与控制卷）
docker compose stop

# 重新启动
docker compose up -d

# 查看运行状态与日志
docker compose ps
docker compose logs --tail 80 api worker web
```

如需使用维护门禁或清理诊断 CLI（通过一次性 `maintenance` profile 运行，避免在 `api`/`worker` 常驻容器暴露 owner 凭据）：

```bash
docker compose --profile maintenance run --rm maintenance python -m app.maintenance status
docker compose --profile maintenance run --rm maintenance python -m app.maintenance close
docker compose --profile maintenance run --rm maintenance python -m app.maintenance open
docker compose --profile maintenance run --rm maintenance python -m app.cleanup_ops health
```

| 现象 | 排查要点 |
| --- | --- |
| `bootstrap` 启动失败 | 检查 `.env` 中 `VSA_DB_*_PASSWORD` 三角色密码是否各不相同，或查看 `docker compose logs bootstrap`。 |
| `/api/health/live` 为 `200`，`/api/health/ready` 为 `503` | 运行 `maintenance python -m app.maintenance status`；若显示 `CLOSED`，核实无异常后执行 `open`。 |
| 端口 `8080` 被占用 | 在 `.env` 修改 `APP_PORT=18081` 等空闲端口后重新执行 `docker compose up -d`。 |
| 媒体校验失败 | 确认本地视频为 MP4/MOV（H.264 视频，AAC/MP3 或无音轨），时长 ≤ 2 小时、大小 ≤ 2 GB。 |
| 完全重置本机测试实例 | **注意会清空全部数据**：执行 `docker compose down -v`。 |
