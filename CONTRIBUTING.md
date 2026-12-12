# 参与共程开发

感谢参与共程。提交问题或改动前，请先确认复现步骤和影响范围，不要在公开讨论中粘贴企业数据、账号、密钥或内部服务地址。

## 本地开发

共程是包含前端、管理后台、分享页、实时协作服务和 Django API 的多包项目。开发环境需要 Docker、Node.js 22、pnpm、Python 3.12 和项目指定版本的 uv；版本及详细规则见 [AGENTS.md](AGENTS.md)。

1. 执行 `./setup.sh`，生成本地环境文件并安装依赖。
2. 执行 `docker compose -f docker-compose-local.yml up`，启动 API 和依赖服务。
3. 在另一个终端执行 `pnpm dev`，启动前端和实时协作服务。
4. 主站、管理后台、分享页、实时服务和 API 的本地端口分别为 3000、3001、3002、3100 和 8000。

测试机的统一启动方式与本地开发不同，见 [部署说明](deployments/enterprise/README.md)。

## 检查与测试

- 使用 `pnpm check:types` 和 `pnpm check:lint` 检查前端；按改动范围运行相关测试。
- 后端使用 `apps/api/pyproject.toml` 和 `uv.lock` 管理依赖，测试方法见 `apps/api/tests/RUNNING_TESTS.md`。
- 数据库迁移通过项目规定的 `makemigrations` 流程生成，并同时更新迁移锁文件。
- 文案遵循项目 i18n 规则；新增文字需同步语言键，并执行 `pnpm --filter=@plane/i18n sync:check`。
- 不要提交 `.env`、模型密钥、数据库备份、真实需求文档、企业内部源码快照或个人凭据。

提交前请核对 [AGENTS.md](AGENTS.md) 中的代码风格、测试、迁移和版权要求。提交问题时请说明复现步骤、预期行为、实际行为及已脱敏的环境信息。
