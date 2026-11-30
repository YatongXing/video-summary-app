# 使用真实千问处理视频

本指南适用于本地与 Bilibili 视频的真实千问与 DeepSeek 模型路径。本地 Qwen 整视频与 DeepSeek 音轨均统一使用千问平台临时 OSS（`GET /api/v1/uploads?action=getPolicy`），无需再配置用户自有的阿里云私有 OSS 桶或 `QWEN_OSS_*` 凭据。

首次部署 014 请按[从这里开始](../GETTING_STARTED.md)配置项目的 `DASHSCOPE_API_KEY`；已有部署请在确认镜像升级后按需从私密配置移除旧的 `QWEN_OSS_*` 参数，并在阿里云控制台退役已不再使用的私有 OSS 桶与 RAM 访问密钥。

## 传输边界与费用说明

- **输入格式与上限**：应用本地上传入口接收不超过 2 GB（2,000,000,000 字节）、最长 2 小时的 MP4/MOV（H.264 视频，AAC 或 MP3 音轨）。本地 Qwen 路径统一先将原片上传至千问平台临时 OSS（当前平台策略单文件上限为 **1,024 MiB / 1 GiB**，超出上限时任务失败并提示 `MODEL_TEMP_UPLOAD_TOO_LARGE`，可压缩视频或改用 DeepSeek），随后携带 `X-DashScope-OssResourceResolve: enable` 调用 `qwen3.8-omni-flash`。
- **等待与重试**：Worker 对单次普通 Qwen 模型请求的默认等待时间为 600 秒（不自动重发）。超时后先核对千问控制台用量，再决定是否手动重试。
- **临时副本清理边界**：千问平台临时 OSS 对象（`oss://dashscope-instant/...`）按供应商规则在 **48 小时**后自然到期清理。应用不再写入 `QWEN_TRANSFER` 清理账本，用户删除任务时也不会即时物理删除平台临时副本。供应商处理副本保留遵守各自平台规则。[千问视频输入文档](https://platform.qianwenai.com/docs/developer-guides/multimodal/vision) · [Qwen3.8-Omni-Flash 上限](https://help.aliyun.com/zh/model-studio/qwen-omni)

## 配置方法

仅需在项目配置中填写按量 `DASHSCOPE_API_KEY`（并确保 `WORKER_PROCESSOR_MODE=qwen`、`MODEL_CALLS_ENABLED=true`）：

~~~dotenv
DASHSCOPE_API_KEY=
DASHSCOPE_BASE_URL=https://maas.qianwenaiapi.com/compatible-mode/v1
QWEN_MODEL=qwen3.8-omni-flash
~~~

入口和就绪检查见[本机运维](../../deploy/README.md)。
