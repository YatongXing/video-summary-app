# Video Summary App 文档索引

[项目首页](../README.md)

| 主题 | 现行入口 |
| --- | --- |
| 入门与依赖 | [从这里开始](GETTING_STARTED.md) · [依赖安装与自检](DEPENDENCIES.md) |
| 产品与验收 | [产品需求（PRD）](PRD.md) · [验收标准（AC）](AC.md) |
| 架构与安全 | [架构与详细设计](ARCHITECTURE.md) · [删除、清理与维护设计](design/DELETION_OPERATIONS.md) |
| 测试与验证 | [端到端测试计划](E2E_TEST_PLAN.md) · [实测验证记录](E2E_TEST_PLAN.md#实测验证记录) |
| 运维与模型 | [本机部署与运维](../deploy/README.md) · [千问模型与临时音频配置](guides/QWEN_OSS.md) · [资源保留与退役规则](../AGENTS.md#本机部署资源保留与退役) |

## 架构决策记录（ADR）

- [ADR-001 模块化应用、持久队列与独立 Worker](adr/ADR-001-modular-app-queue-worker.md)
- [ADR-002 因受阻任务有限越过队首](adr/ADR-002-conditional-bypass.md)
- [ADR-004 MVP 架构基线及实施默认](adr/ADR-004-approved-mvp-architecture-baseline.md)
- [ADR-005 删除、内容访问与备份边界](adr/ADR-005-cr-001-deletion-troubleshooting.md)

## 构建与迁移基线指纹

- [冻结迁移基线指纹](baseline/cr-wp07a-fingerprints.json)：`001`～`011` 迁移与基线前端 SHA-256。
- [014 迁移与运行模块指纹](baseline/stage-c-014-fingerprints.json)：供 `verify_s3_12.py` 与升级校验工具核对。
