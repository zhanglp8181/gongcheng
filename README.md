# 共程 · 项目与数字员工协作平台

从需求到运维，让人和数字员工一起推进项目。

共程提供项目、工作项和模块管理，并支持把需求文档交给 Hermes 智能体拆分为可审核的功能点。需求人员确认后，系统可按模块负责人派发研发任务，并跟踪测试、缺陷修复、发布和业务确认。

## 当前能力

- 需求文档支持 DOCX、PDF、Markdown 和 TXT；点击文件名可在右侧预览，原文件可在预览面板内下载。
- 项目可维护模块职责与负责人；需求拆分时读取当前模块信息和启用的项目 Skill。拆分结果需由人员审核。
- 待澄清问题默认阻止派单；有权限的需求负责人可填写原因和最晚解决节点后例外放行。
- 测试失败可关联缺陷，修复后重新交接与复测；发布后由需求人员进行业务确认。
- 管理员可查看和维护 Hermes 的 SOUL、记忆、Skill 和工具启停配置；工具源码仅供查看。
- Codex、Claude Code 和自动化测试提供接口预留；适配器未配置时明确显示不可用，不代表已经执行研发或测试。

自动记忆写入默认关闭。功能状态及验收边界以实施记录和实际部署为准。

## 测试环境启动

在项目根目录执行：

```bash
./app.sh
```

主页面、管理后台和分享页面分别使用 `6676`、`6677`、`6678` 端口。常用命令：

```bash
./app.sh status             # 查看状态
./app.sh logs               # 查看日志；也可在后面指定服务名
./app.sh stop               # 停止服务，保留数据库和存储数据
```

首次启动前需准备 Docker、Docker Compose，以及可复用的 PostgreSQL、MinIO 和 Hermes 原生运行环境。当前部署配置要求 PostgreSQL 和 MinIO 容器分别名为 `devdeps-postgres16`、`devdeps-minio`，并连接 `postgres-network` 和 `minio-network`；项目会创建自己的数据库、数据库账号、存储桶和存储账号。Redis 和 RabbitMQ 使用项目专用容器，不映射宿主机端口。

首次启动可以设置访问地址、管理员邮箱和已准备好的 Hermes 运行环境：

```bash
PLANE_PUBLIC_HOST=example.test \
PLANE_ADMIN_EMAIL=admin@example.test \
PLANE_HERMES_SOURCE_RUNTIME=/path/to/hermes-runtime \
./app.sh
```

运行环境目录需要包含 `source/` 和 `venv/lib/python3.14/site-packages/`。首次启动生成的 `.env.enterprise` 和管理员初始密码文件仅供服务器账号读取；不要将它们、智能体运行数据或数据库备份上传至仓库。已有配置和管理员密码在后续启动时继续使用。测试环境使用 HTTP；正式对外访问需要配置企业受控的 HTTPS 入口。

更多部署细节见 [测试环境部署说明](deployments/enterprise/README.md)。

## 开发与验证

这是包含 Web、管理后台、分享页、实时协作服务和 Django API 的多包项目。前端使用 pnpm，后端依赖和锁定版本使用 uv。项目内开发命令及迁移规范见 [AGENTS.md](AGENTS.md)，本地开发方式见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 许可和来源

共程基于 Plane 开源项目进行二次开发，保留原项目及第三方的版权声明。源代码按 [GNU Affero General Public License v3.0](LICENSE.txt) 提供，详见 [COPYRIGHT.txt](COPYRIGHT.txt) 和各文件中的许可声明。研究院标识使用还需按其正式品牌规范核对。
