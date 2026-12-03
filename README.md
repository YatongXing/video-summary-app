# Video Summary App

在 Windows 本机导入本地 MP4/MOV 视频或 Bilibili BV 播放页（支持优先平台字幕、独立音轨或勾选「结合画面」），选择输出语言（中文/英文）、4 种笔记风格（详细解析/精简速览/教程步骤/会议纪要）及可选补充要求，由独立 Worker 调用千问/DeepSeek 生成结构化单语纯 Markdown 笔记，支持纯阅读浏览、折叠原语种字幕、复制全文与导出 `.md`。

## 第一次使用

**先打开[从这里开始](docs/GETTING_STARTED.md)**。指南覆盖环境检查、前后端构建、数据库初始化与本机启动。

| 你手头有什么 | 选哪条路 |
| --- | --- |
| 想修改源码或在本机调试前端 | [路线 A · 本机 Node 构建前端](docs/GETTING_STARTED.md#路线-a--用本机-node-构建前端)，配合 Docker Compose 启动服务。 |
| 只想在本机运行，已安装 Docker Desktop | [路线 B · 在 Docker 内构建前端](docs/GETTING_STARTED.md#路线-b--在-docker-内构建前端)，无需在本机安装 Node 或 Python。 |

首次配置 Docker、WSL 2 或 Node.js 可先查阅[依赖安装与自检](docs/DEPENDENCIES.md)。离线模式可用于验证完整流程；需要生成真实视频笔记时，请按指南配置模型凭据。默认模型为 `Qwen3.8-Omni-Flash`，完整部署亦提供可选的 `DeepSeek-V4.1-Flash`。

## 已有实例与开发验证

- 本机正式实例 `vsa-local` 运维、门禁切换与回退操作见[本机部署与运维](deploy/README.md)。
- 开发者可从仓库根目录运行以下命令，重新构建隔离 API、Worker 和 Web 容器并使用模拟模型与千问临时音频上传验证本地导入、笔记展示、导出与删除：

~~~powershell
py -3.11 backend/tools/verify_source_build.py
~~~

[文档索引](docs/README.md) · [产品需求](docs/PRD.md) · [验收标准](docs/AC.md) · [端到端测试计划](docs/E2E_TEST_PLAN.md)

## 授权说明

本项目目前未指定开源许可证；第三方依赖适用各自许可证。
