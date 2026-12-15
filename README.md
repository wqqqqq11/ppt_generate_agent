# 项目启动与关闭

使用 Docker Compose 运行项目。启动前打开 Docker Desktop，确认 Linux 引擎已运行，并在项目根目录执行以下命令。

首次使用时，将 `.env.example` 复制为 `.env`，填写其中的数据库和 Redis 配置。

## 首次启动或修改代码后启动

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --build --wait
```

## 日常启动

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --wait
```

启动成功后，打开 [课件工作台](http://localhost:8000)。

## 查看日志

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app logs -f
```

## 关闭项目

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app down
```

## 教材图片入库和按单元检索

项目的 PostgreSQL 17 镜像包含 pgvector。按上面的「首次启动或修改代码后启动」升级数据库。使用独立 PostgreSQL 时，先安装 pgvector，再执行 `alembic upgrade head`。已有 Compose 数据卷仍用于数据库持久化。

在宿主机 PowerShell 进入项目的 `backend` 目录。下面的命令使用宿主机的 `DATABASE_URL` 和默认 `DATA_ROOT`。Docker 通过只读挂载读取导入的素材。如果自定义宿主机 `DATA_ROOT`，请将 Compose 的 `TEXTBOOK_ASSETS_HOST_DIR` 指向同一个 `data/assets/textbooks` 目录。

```powershell
Set-Location backend
$manifest = '../library/english/grade-03/upper/manifest.json'

# 核对路径、文件哈希和图片格式。此步不需要模型或数据库。
uv run --locked python -m app.cli textbook-images import --manifest $manifest --dry-run

# 安装本地模型推理依赖，并用 Unit 1 试跑。
uv sync --locked --group image-embedding
uv run --locked --group image-embedding python -m app.cli textbook-images import --manifest $manifest --unit unit-01

# 验证文字到图片的检索和来源页码。
uv run --locked --group image-embedding python -m app.cli textbook-images search --manifest $manifest --unit unit-01 --query '两个学生初次见面，互相介绍姓名'

# 试跑通过后导入整册。已生成的向量会复用。
uv run --locked --group image-embedding python -m app.cli textbook-images import --manifest $manifest
```

默认加载项目根目录 `models/Qwen3-VL-Embedding-2B/` 的完整本地快照，可通过 `--model-dir` 指定其他位置。默认使用可用的 CUDA，否则使用 CPU。可用 `--device cuda` 要求使用显卡。模型离线生成 1024 维向量。表格截图保留在清单里，图片导入命令会跳过它们。

重复导入时，内容相同的素材复用向量。修改页码或单元只更新来源字段。导入负责同步所选单元或整册，清单已移除的条目将从本册的检索范围移出。验证通过后可再把该检索服务接入课件生成流程。
