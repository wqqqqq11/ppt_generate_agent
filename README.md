# PPT 生成 Agent

按教材单元和原生 PPTX 模板生成课件，支持自定义 4–20 页、网页编辑、保存、历史修订、播放和下载。用户流程为：选模板 → 确认大纲 → 后台生成素材与课件。

模板上传后自动生成 `bindings.json`，保留原生 PPTX 作为视觉和动画依据。对象支持 `替换文字_`、`替换图片_`、`替换音频_`、`替换视频_` 和 `固定_`，音视频需真实嵌入。制作要求见 [模板规范](docs/TEMPLATE_SPEC.md)。

大纲按模板能力统筹，逐页默认两路并行、独立保存，失败时局部修复。图片先检索本地库，最高相似度低于配置阈值（默认 `0.5`）时调用素材服务；动态音频只规划带完整歌词的教学歌曲，视频按服务支持比例生成。确认大纲后自动生成、取回并嵌入素材，无逐项确认步骤。

生成取消后可基于已有大纲和素材任务继续。网页协调媒体播放、对象步骤和自动换页，离页停止播放；浏览器效果为近似呈现，完整效果以下载的 PPTX 为准。模板删除及重新生成保留已固定输入和历史课件。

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
| `ASSET_MCP_URL` | 素材服务地址，当前约定 `http://218.61.32.141:30900/mcp` |
| `TEXTBOOK_MODELS_HOST_DIR` | 自定义宿主机模型目录；默认使用项目 `models/Qwen3-VL-Embedding-2B/` |
| `TEXTBOOK_GPU_DEVICE_ID` | 宿主机 GPU 编号，默认 `0` |
| `LIBRARY_ROOT` / `LIBRARY_HOST_DIR` | 宿主机 CLI 资料库及 Compose 挂载来源，默认均使用项目 `library/` |
| `TEXTBOOK_ASSETS_HOST_DIR` | 已入库图片挂载来源，默认使用项目 `var/data/assets/textbooks/` |

其他配置、镜像源、依赖和素材服务限制见 [.env.example](.env.example) 与 [运行维护](docs/OPERATIONS.md)。

## 启动、日志与关闭

以下命令在项目根目录执行。

```powershell
# 首次启动，或代码、依赖更新后重建
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --build --wait

# 日常启动，或应用配置变更后重新创建容器
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --wait

# 查看日志
docker compose --env-file .env -f docker/compose.yaml --profile app logs -f

# 关闭服务，保留数据卷
docker compose --env-file .env -f docker/compose.yaml --profile app down
```

启动会执行数据库迁移，并等待教材模型加载和 Worker 就绪。完成后打开 [课件工作台](http://localhost:8000)。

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

## 维护文档

- [实现说明](docs/IMPLEMENTATION.md)：当前流程、模块职责、能力边界及简短优化清单。
- [运行维护](docs/OPERATIONS.md)：配置、教材入库、素材接口、恢复排障、备份和核对范围。
- [模板规范](docs/TEMPLATE_SPEC.md)：对象命名、绑定、原生媒体和模板管理。
- [协作规则](AGENTS.md)：代码与页面质量、数据保护和产出约定。
