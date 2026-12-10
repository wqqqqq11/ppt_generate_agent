# PPT 生成 Agent

教学课件生成项目。当前已完成架构文档和后端依赖基线，业务代码尚未初始化。

- [技术路线与文档导航](docs/PPT生成Agent技术路线.md)
- [项目架构与目录](docs/PPT生成Agent技术路线/07-项目架构与代码目录.md)
- [技术栈与 uv 环境管理](docs/PPT生成Agent技术路线/05-技术栈与环境管理.md)

## Python 环境（Windows / PowerShell）

使用 Python 3.12 和 uv，从仓库根目录执行：

```powershell
uv venv --python 3.12 .venv
uv pip sync requirements-dev.txt --python .venv/Scripts/python.exe
uv pip check --python .venv/Scripts/python.exe
```

仅需运行依赖时，将 requirements-dev.txt 替换为 requirements.txt。Linux 的虚拟环境解释器路径为 .venv/bin/python。uv pip sync 会按选定清单同步指定虚拟环境，开发环境应使用包含运行依赖的 requirements-dev.txt。

填写根目录 .env 中的 LLM_API_KEY、LLM_BASE_URL 和 LLM_MODEL；字段示例见 [.env.example](.env.example)。实际密钥不提交 Git。

使用浏览器排版时另行安装与 Python Playwright 包匹配的 Chromium：

```powershell
uv run --no-project --python .venv/Scripts/python.exe python -m playwright install chromium
```

PostgreSQL、Redis、浏览器系统依赖和字体不由 requirements.txt 安装。Celery Worker 按架构在 Linux 容器或 WSL/Linux 运行；前端依赖由 pnpm 管理。

## Docker 环境

部署文件：[Dockerfile](docker/Dockerfile)、[compose.yaml](docker/compose.yaml)。

当前 Compose 提供 PostgreSQL 17.12 和 Redis 7.4.12，镜像固定到已核实的多平台摘要。数据库、队列各用独立容器和持久卷，只向本机 127.0.0.1 发布端口。

docker 目录只保留 Dockerfile 和 compose.yaml，Redis 参数直接写入 Compose。Dockerfile 当前构建 Python 3.12 与 uv 管理的后端依赖基础镜像，默认只显示 Python 版本；业务代码完成后，API/Worker 共用它并分别指定启动命令。前端仍在本机用 Vite 开发。后续按 [项目架构](docs/PPT生成Agent技术路线/07-项目架构与代码目录.md) 接入实际应用服务。

### 启动与检查

从仓库根目录执行，需要 Docker Desktop 的 Linux Engine 或 Linux Docker Engine 正在运行：

```powershell
docker compose --env-file .env -f docker/compose.yaml config --quiet
docker compose --env-file .env -f docker/compose.yaml up -d --wait
docker compose --env-file .env -f docker/compose.yaml ps
docker compose --env-file .env -f docker/compose.yaml logs --tail 100 postgres redis
```

.env 已提供本机数据库/Redis 配置；新环境参考根 .env.example，填写 PostgreSQL 和 Redis 密码。生成的本机密码为 URL 安全字符，示例密码只是占位符。若自定义密码含 URL 保留字符，DATABASE_URL/REDIS_URL 中的密码部分必须正确编码，或者由后端从各配置字段构造连接 URL。

避免直接展示完整 docker compose config 或 docker inspect 的环境输出；config --quiet 只检查配置，不打印凭据。Compose 仅把各服务必需的数据库/队列变量传入容器，不把整个 .env 或 LLM API Key 传入。

### 连接位置与持久化

| 客户端位置 | PostgreSQL 地址 | Redis 地址 |
|---|---|---|
| Windows/宿主机上的 API 或工具 | 127.0.0.1:POSTGRES_PORT | 127.0.0.1:REDIS_PORT |
| 后续接入同一 backend 网络的 API/Worker 容器 | postgres:5432 | redis:6379 |

根 .env 的 DATABASE_URL/REDIS_URL 供宿主机使用；容器使用 DATABASE_URL_DOCKER/REDIS_URL_DOCKER 对应的值注入通用 DATABASE_URL/REDIS_URL。不要在容器里用 localhost 连接另一个服务。该变量映射在后续 API/Worker 服务中配置，本次未创建应用服务。

- PostgreSQL：Compose 命名卷 postgres_data 挂到 /var/lib/postgresql/data，匹配当前 PostgreSQL 17 镜像。
- Redis：命名卷 redis_data 挂到 /data，启用 AOF everysec，采用 noeviction；达到内存限制时返回错误，不通过淘汰策略丢弃队列消息。
- 实际卷名由 Compose 项目名加前缀。本机 library/var 的应用文件目录与数据库卷独立，后续按存储规范挂载。
- 服务日志写容器标准输出，由 Docker json-file 驱动按每文件 10MB、最多 3 个轮转；业务日志路径规范不变。

固定项目名用于稳定关联数据卷；通过 -p 创建独立实例时，必须同时配置独立宿主机端口和凭据。不要把开发卷复用于自动化测试。

### 停止与重建

```powershell
docker compose --env-file .env -f docker/compose.yaml stop
docker compose --env-file .env -f docker/compose.yaml down
```

stop 停止容器；down 删除容器和网络，命名卷保留。不要在日常停止命令中添加删除数据卷的选项。重建容器后，PostgreSQL 使用已有卷中的数据库；修改 POSTGRES_USER/DB/PASSWORD 不会自动修改已初始化的数据库账户，需要执行数据库管理操作同步更新。

Redis 密码在服务启动时应用，修改后需重新创建服务，并同步客户端配置。AOF 不替代任务表、outbox 和幂等恢复，也不替代备份。

### 初始化与后续部署

PostgreSQL 镜像仅创建初始数据库和初始化账户；不会创建项目业务表、LangGraph 表或默认资料。业务表后续通过 Alembic 迁移，检查点按对应组件初始化，基础数据通过幂等管理命令写入。

POSTGRES_USER 是官方镜像的初始化管理员账户。本配置用于本机开发；商用部署应分离应用与迁移权限、使用独立凭据与备份策略，并固定实际部署镜像。升级 PostgreSQL 大版本须安排数据迁移，不能只换镜像标签继续使用旧数据卷。

参考：[PostgreSQL 官方镜像](https://hub.docker.com/_/postgres)、[Redis 官方镜像](https://hub.docker.com/_/redis)、[Docker Compose](https://docs.docker.com/compose/)。

### 构建 Python 依赖基础镜像

```powershell
docker build -f docker/Dockerfile -t ppt-agent-backend-base .
docker run --rm ppt-agent-backend-base
```

Dockerfile 与 Compose 目前独立使用：构建基础镜像不会启动 API，Compose 默认仅启动 PostgreSQL/Redis。镜像不包含浏览器、字体或尚未创建的业务代码；后续应用/渲染能力落地时在同一 Dockerfile 内扩展。

## 依赖文件与更新

| 文件 | 用途 |
|---|---|
| requirements.in | 直接运行依赖与兼容范围，人工维护 |
| requirements.txt | uv 解析的精确运行版本及传递依赖，生成文件 |
| requirements-dev.in | 在运行版本基础上添加测试/静态检查工具 |
| requirements-dev.txt | 精确开发环境清单，包含全部运行依赖 |

重新解析时先运行依赖、再开发依赖：

```powershell
uv pip compile requirements.in --python-version 3.12 --universal --no-strip-extras --annotation-style line --output-file requirements.txt
uv pip compile requirements-dev.in --python-version 3.12 --universal --no-strip-extras --annotation-style line --output-file requirements-dev.txt
```

已有输出文件会约束原有版本。明确升级某包时，对第一条命令增加 --upgrade-package 包名，再重新生成开发清单并验证；禁止直接拼写生成文件中的传递依赖版本。

当前采用 requirements 文件配合 uv 管理。后续创建 backend/pyproject.toml 和 uv.lock 后，以它们作为唯一依赖声明/解析结果，requirements 文件改为导出产物，避免维护两套独立版本。
