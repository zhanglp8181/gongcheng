# 共程测试环境

在测试机的项目根目录运行 `./app.sh` 启动，`./app.sh status` 查看状态，
`./app.sh logs [服务名]` 查看日志，`./app.sh stop` 停止。停止不会删除数据卷、
PostgreSQL 数据库或 MinIO 存储桶。

首次启动前可通过环境变量指定浏览器访问地址和管理员邮箱，例如：

```bash
PLANE_PUBLIC_HOST=example.test PLANE_ADMIN_EMAIL=admin@example.test ./app.sh
```

首次启动会创建仅当前用户可读的 `.env.enterprise`，其中包含实例密钥及专属数据库、
MinIO 用户信息。后续启动会沿用这些值。管理员首次初始化成功后，初始密码保存在
仅当前用户可读的 `.plane-admin-password` 中；已有管理员的密码不会被启动脚本重置。

三个入口分别监听 6676（主界面）、6677（管理后台）和 6678（分享页面）。每个入口
的反向代理也转发 API、实时协作和当前实例的对象存储请求。此配置为 HTTP 测试环境配置。

部署复用测试机的 `devdeps-postgres16` 和 `devdeps-minio`，为当前实例生成独立数据库、
数据库用户、存储桶、MinIO 用户和仅限该桶的策略；Redis 和 RabbitMQ 则使用独立容器，
不占用宿主机端口。启动前请确认共享容器及其 `postgres-network`、`minio-network` 可用。

测试镜像从 `uv.lock` 导出并校验固定版本与哈希，PostgreSQL 驱动使用同版本的
`psycopg-binary` 预编译包。项目原有生产镜像仍使用 `psycopg-c` 源码构建。

用户提供的研究院标识截图用于确定排版；标志图形来自[公开招聘资料](https://jyw.qhu.edu.cn/docs/2022-04/4ee63a8c14f445c2af34646e06f715e1.pdf)中原始图片，
通过 SVG 视口显示研究院图形，并保留原文件。项目及第三方的版权和许可证信息仍保留。
