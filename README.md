# PPT 生成 Agent

上传按对象命名规范制作的原生 PPTX 模板，按教材单元生成课件，在网页编辑、分步播放并下载 PPTX。模板采用 `template.pptx + bindings.json`，解析和绑定自动完成。

服务方在 PowerPoint/WPS 选择窗格中将对象命名为 `替换文字_<用途>`、`替换图片_<用途>` 或 `固定_<用途>`，保留正式示例内容；系统识别封面、目录、正文及结束页，记录示例、容量和原生动画关联。固定背景板与装饰不会被模型改成教材配图。仅接受该命名规范，不兼容未命名旧模板。制作及验收见 [模板规范](docs/PPT生成Agent技术路线/09-完整模板包.md)。

导入仅解析、绑定、校验并生成原文件预览，不强制示例试填。大纲阶段统一规划全课，逐页填写默认两路并行、分别保存；确认前及最终生成保留实际内容核对。生成时清空原模板备注，不另写教学备注。

网页支持常见切换效果、方向、时长及自动换页，复杂效果采用淡入淡出近似呈现。已有课件首次打开时补读切换信息并复用背景缓存，无需重新解析模板或生成课件；完整效果以 PPTX 为准。

PPTX 上传、处理和解压总字节数不设置大小上限，结构及资源合法性仍校验。派生文件清理失去引用的旧图片和多余备注关系，保留固定背景及共享资源，上传原件不变。

模板中心支持删除模板：删除后停止导入、退出模板列表，不能用于新建课件；已有课件及已固定模板输入的生成任务保留。删除采用逻辑删除，原生包继续保留以支持历史追溯和已创建任务。

## 首次配置

- 安装 Docker Compose，准备 NVIDIA 容器 GPU 环境；教材 Worker 使用本地向量模型。
- 完整模型快照放在 `models/Qwen3-VL-Embedding-2B/`，教材 PDF、Markdown、清单和图片放在 `library/<学科>/<年级>/<册次>/`。
- 在项目根目录准备 `.env`，已有配置直接沿用：

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

填写 `.env` 中的实际值：

| 配置 | 用途 |
|---|---|
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | 数据库名称和凭据 |
| `REDIS_PASSWORD` | Redis 凭据 |
| `DATABASE_URL` / `REDIS_URL` | 宿主机 CLI 连接地址 |
| `DATABASE_URL_DOCKER` / `REDIS_URL_DOCKER` | 容器内部连接地址，使用 Compose 服务名 |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | OpenAI 兼容模型接口 |
| `TEXTBOOK_MODELS_HOST_DIR` | 自定义宿主机模型目录；默认使用项目 `models/Qwen3-VL-Embedding-2B/` |
| `TEXTBOOK_GPU_DEVICE_ID` | 宿主机 GPU 编号，默认 `0` |
| `LIBRARY_ROOT` / `LIBRARY_HOST_DIR` | 宿主机 CLI 资料库及 Compose 挂载来源，默认均使用项目 `library/` |
| `TEXTBOOK_ASSETS_HOST_DIR` | 已入库图片挂载来源，默认使用项目 `var/data/assets/textbooks/` |

Compose 默认模型请求超时 180 秒、输出预算 32768 token，分别由 `LLM_TIMEOUT_SECONDS`、`LLM_MAX_TOKENS` 调整。其他配置见 [.env.example](.env.example) 和 [环境管理](docs/PPT生成Agent技术路线/05-技术栈与环境管理.md)。

## 启动、日志与关闭

以下命令在项目根目录执行。

```powershell
# 首次启动，或代码、依赖更新后重建
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --build --wait

# 日常启动，或应用配置变更后重新创建容器
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --wait

# 查看应用日志
docker compose --env-file .env -f docker/compose.yaml --profile app logs -f api worker textbook-worker outbox

# 关闭服务，保留数据卷
docker compose --env-file .env -f docker/compose.yaml --profile app down
```

启动会执行数据库迁移，并等待教材模型加载和 Worker 就绪。完成后打开 [课件工作台](http://localhost:8000)。

## 教材图片入库

宿主机 CLI 需要 Python 3.12、uv，以及与教材 Worker 一致的完整模型快照。数据库须已启动并完成迁移；清单路径按实际教材调整。

```powershell
# 在项目根目录释放教材 Worker 占用的 GPU
docker compose --env-file .env -f docker/compose.yaml --profile app stop textbook-worker

Set-Location backend
$manifest = '../library/english/grade-03/upper/manifest.json'
uv run --locked --group image-embedding python -m app.cli textbook-images import --manifest $manifest

# 回到项目根目录，恢复教材 Worker
Set-Location ..
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --wait textbook-worker
```

`--unit unit-01` 可限定入库单元；重复入库复用相同资产和 profile 的向量，并按清单同步所选范围。自定义宿主机 `DATA_ROOT` 时，将 `TEXTBOOK_ASSETS_HOST_DIR` 指向同一个 `data/assets/textbooks` 目录。资料要求和检索命令见 [教材与上传资料](docs/PPT生成Agent技术路线/06-上传资料处理与生成规范.md)。

## 数据保存

| 数据 | 位置 |
|---|---|
| 教材原件与清单 | 宿主机 `library/`，容器只读挂载 |
| 向量模型 | 宿主机模型目录，教材 Worker 只读挂载 |
| 已入库教材图片 | 宿主机 `var/data/assets/textbooks/` 或指定挂载目录 |
| 上传模板、绑定、课件、预览和任务文件 | Compose 的 `app_data` 数据卷，容器路径 `/app/var` |
| 数据库与消息数据 | `postgres_data`、`redis_data` 数据卷 |

正式模板包位于 `DATA_ROOT/data/native-templates/<模板ID>/packages/<包指纹>/`。直接本机运行时 `DATA_ROOT` 默认是项目 `var/`；Compose 数据卷不直接对应此 Windows 目录。

普通关闭和重建保留命名卷；删除卷会删除其中数据。备份需同时保留数据库、运行卷及教材/图片原件。人工截图、报告和样本放 `outputs/`，UI 证据放 `outputs/verification/`。

架构与专题见 [技术路线](docs/PPT生成Agent技术路线.md)，功能范围见 [实现状态](docs/IMPLEMENTATION.md)。
