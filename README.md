# 项目启动与关闭

使用 Docker Compose 统一运行 API、普通 Worker、教材生成 Worker、投递器、数据库和 Redis。在项目根目录执行以下命令，所有服务在后台运行。

开发文档以当前代码为基线：[技术路线与专题导航](docs/PPT生成Agent技术路线.md)、[实现状态与限制](docs/IMPLEMENTATION.md)。日常启停和入库操作以本文为准。

后端数据契约集中在 backend/app/schemas/，按 common、visual、presentation、document、generation、template 分工；API、服务和管理脚本显式引用对应模块。

首次使用时，将 `.env.example` 复制为 `.env`，填写其中的数据库和 Redis 配置。

模型请求默认 `LLM_MAX_TOKENS=32768`、`LLM_TIMEOUT_SECONDS=180`，供大纲和 PPT 内容生成共用，可在 `.env` 调整。已有 `.env` 中的显式值会覆盖默认值；修改后重新创建容器生效，代码更新后使用下面的构建启动命令。

教材 Worker 使用 NVIDIA GPU。Windows 的 Docker Desktop 需使用 WSL 2 后端并安装支持 GPU 的 NVIDIA 驱动，Linux 服务器需配置 NVIDIA Container Toolkit；参见 [Docker GPU 前提条件](https://docs.docker.com/desktop/features/gpu/) 和 [Compose GPU 配置](https://docs.docker.com/compose/how-tos/gpu-support/)。模型完整快照应已下载到 `models/Qwen3-VL-Embedding-2B/`。自定义目录在 `.env` 中设置 `TEXTBOOK_MODELS_HOST_DIR`；此值指向宿主机上的实际模型目录。

## 首次启动或修改代码后启动

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --build --wait
```

## 日常启动

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --wait
```

启动成功后，打开 [课件工作台](http://localhost:8000)。

`textbook-worker` 随同一条 Compose 命令启动，加载本地模型并消费教材任务。`--wait` 等待模型加载及 Worker 就绪。首次构建会安装 CUDA/PyTorch 等推理依赖，镜像较大；后续重启复用镜像，模型权重通过只读挂载读取。

## 查看日志

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app logs -f
```

只查看教材 Worker：

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app logs -f textbook-worker
```

## 关闭项目

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app down
```

关闭不会删除数据库和运行数据。模型权重、教材原件和已导入图片保存在宿主机目录。教材任务执行时，Worker 最多等待 16 分钟完成当前任务后退出；被强制终止的任务按现有租约机制恢复。

## 教材图片入库和按单元检索

项目的 PostgreSQL 17 镜像包含 pgvector。按上面的「首次启动或修改代码后启动」升级数据库。使用独立 PostgreSQL 时，先安装 pgvector，再执行 `alembic upgrade head`。已有 Compose 数据卷仍用于数据库持久化。

图片入库属于按需管理操作。若应用已启动，先在根目录停止教材 Worker 以释放 GPU，避免入库程序与生成进程同时加载模型导致显存不足；API、数据库和普通 Worker 可以继续运行：

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app stop textbook-worker
```

在同一个 PowerShell 进入项目的 `backend` 目录。下面的命令使用宿主机的 `DATABASE_URL` 和默认 `DATA_ROOT`。Docker 通过只读挂载读取导入的素材。如果自定义宿主机 `DATA_ROOT`，请将 Compose 的 `TEXTBOOK_ASSETS_HOST_DIR` 指向同一个 `data/assets/textbooks` 目录。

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

入库完成后回到根目录，恢复教材 Worker：

```powershell
Set-Location ..
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --wait textbook-worker
```

默认加载项目根目录 `models/Qwen3-VL-Embedding-2B/` 的完整本地快照，可通过 `--model-dir` 指定其他位置。默认使用可用的 CUDA，否则使用 CPU。可用 `--device cuda` 要求使用显卡。模型离线生成 1024 维向量。表格截图保留在清单里，图片导入命令会跳过它们。

重复导入时，内容相同的素材复用向量。修改页码或单元只更新来源字段。导入负责同步所选单元或整册，清单已移除的条目将从本册的检索范围移出。前端教材目录直接读取入库记录。

## 按教材单元生成课件

PDF、Markdown、`manifest.json` 和各单元图片目录统一放在 `library/<subject>/<grade>/<volume>/` 下，例如 `library/english/grade-03/upper/`。册次使用 `upper`、`lower`。应用按清单定位原件并核对哈希；文件名无需修改。Compose 默认只读挂载项目 `library/`。自定义目录时，同时设置宿主机 `LIBRARY_ROOT` 和 Compose 的 `LIBRARY_HOST_DIR`。

修改代码后，先在根目录重新构建应用：

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --build --wait
```

教材 Worker 已包含在 Compose 的 `app` 配置中，无需额外终端。它在独立镜像中安装锁定版本的本地推理依赖，单进程串行消费 `textbook` 队列，后续任务复用已加载模型。API 和普通 Worker 使用轻量应用镜像，所有容器共享 `app_data`，并读取相同的教材及图片挂载目录。Worker 使用容器内部的数据库和 Redis 地址；原有宿主机图片入库命令仍使用宿主机地址。

`.env` 中可设置 `TEXTBOOK_GPU_DEVICE_ID`（宿主机物理 GPU 编号，默认 `0`）、`TEXTBOOK_WORKER_MEMORY_LIMIT`（容器系统内存上限，默认 `8g`，不含显存）和 `TEXTBOOK_WORKER_START_PERIOD`（冷启动健康检查宽限期，默认 `180s`）。容器明确使用 CUDA，GPU 不可用时启动报错。`TEXTBOOK_EMBEDDING_DEVICE` 和 `TEXTBOOK_MODEL_DIR` 继续供宿主机入库 CLI 使用；容器模型路径固定为 `/app/models/Qwen3-VL-Embedding-2B`，由 `TEXTBOOK_MODELS_HOST_DIR` 控制实际挂载来源。

`TEXTBOOK_IMAGE_MIN_SCORE` 默认 `0.25`，根据素材效果调整。同一教材存在多个向量版本时，设置 `TEXTBOOK_EMBEDDING_PROFILE`，与当前本地模型的 profile 保持一致。Compose 与宿主机 CLI 均使用项目锁定的推理依赖及相同模型权重，无需因容器化重新入库。

模型目录不存在时挂载会直接失败，不会自动创建空目录。若日志提示模型不完整，核对权重和配置文件；GPU 错误时检查 Docker 的 GPU 支持及 GPU 编号；启动超出宽限期时，根据机器加载速度调整 `TEXTBOOK_WORKER_START_PERIOD`。健康检查在模型加载且 Celery 消费者就绪后通过，不会因串行 Worker 正在执行课件任务而误报不健康。

在备课页依次选择年级、学科、教材册次、单元。选项来自实际资料库；缺少原件或配图未入库的单元显示具体原因。默认 8 个逻辑页面，可展开「课件设置」调整页数和完整模板。

系统按 PDF 页码提取单元原生文字并保留逐页引用，Markdown 用于来源完整性核对。任务固定本轮正文和图片候选范围；单元内容、原件或入库版本后续变化不会替换在途任务的来源。系统根据单元内容和指定页数规划目标、教学环节及页面，确认大纲后才生成 PPT。

教材配图通过中英文文本向量检索，仅查询本轮固定的单元图片。相似度不足时不绑定；草稿声明的教学图片不能绑定时明确失败并保留草稿，不跨单元兜底；查询文字、图片 ID、来源页码和分数保存在任务报告 `imageRetrieval` 中。沿用现有三张教材表与资料快照表，无新增数据库迁移。历史自由输入任务仍可查看、确认、取消和重试。

人工检查可从一个已入库单元开始：核对大纲的单元内容、教学目标和页面安排，确认后打开课件核对正文和配图，再导出 PPTX 检查办公软件中的显示效果。新建任务和文档不包含授课时长、环节分钟数或单课时范围字段。当前文档与生成请求协议为 0.4.0，旧模板、旧课件及旧生成任务不再兼容或展示；原数据库记录和教材素材没有被清理。

封面允许主题、副标题、引导问题等短句，content 沿用最多 3 条、每条 100 个字符的统一限制；实际排版仍需通过字号及溢出检查。检查 Making friends 单元时，若封面同时出现 `Making friends` 与 `How do we make friends?`，两条内容应正常保留，不再仅因条数为二触发整份内容修复。

图片显示与导出通过 `assets` 记录读取受管原件。编辑素材库列出已上传图片，教材生成通过单元向量检索绑定图片。人工检查时，可分别确认素材库空状态、上传后插入/换图、教材配图，以及已保存课件的原图显示和导出。请保留数据库对应的 `DATA_ROOT/data/assets/` 原件，勿将其当作可随源码清理的文件。

## 完整模板包

模板以 definitions/templates/<模板ID>/ 为一个完整交付单元，入口 template.json 引用同目录的 theme.json、styles.json、tone.json、layouts.json、bindings.json、animations.json 与固定素材。目录不按学科分类、不设模板版本、不使用全局主题或跨包继承。当前提供 clean-light（小学课堂），接入已有母版解析的 12 个版式、2 个装饰素材和 4 种入场效果；不再保留青绿、深蓝配色入口。新建课件在设置中选择完整模板，编辑器显示当前模板名称。

[模板包协议、维护和能力边界](docs/PPT生成Agent技术路线/09-完整模板包.md)。在 backend 目录做静态配置校验：

~~~powershell
uv run --locked python -X utf8 -m app.cli check-templates
~~~

命令校验严格字段、引用、绑定、几何、素材和双端执行能力，报告未绑定槽位与网页近似效果；不连接数据库、不调用模型、不生成 PPT。修改模板或代码后，在根目录按本文的 up --build --wait 命令重建全部应用服务。

生成失败时保留任务 ID、任务报告和对应 Worker 日志。非预期异常会记录完整堆栈，报告 details 包含 exceptionType，KeyError 还包含 missingKey；这些诊断用于区分程序错误与内容、引用或排版校验失败。

字体由前端依赖提供；构建时自动将依赖自带许可证复制到 frontend/dist/licenses/Noto-Sans-SC-LICENSE.txt，并随前端一起进入 Docker 镜像。不再在 definitions/fonts 下维护许可证副本。

模板通过 bindings.json 将教学语义绑定到具体区域，不再要求固定角色和槽位名。编译检查完整内容覆盖、类型、条数、估算容量和同时可见区域重叠，之后仍做真实排版；不能装入时明确失败，不截断或删除内容。实际图片比例参与兼容版式评分。逻辑页数继续由任务决定，不固定为原母版九页。

网页按点击顺序播放入场，圆形裁切和随机线条的网页呈现按能力报告标为近似。PPTX 写入四种受控原生入场；答案按原包声明继续展开成问题/答案投影片，报告模式为 native-entrances-expanded-reveal。原生代码已接入，实际 PowerPoint/WPS 效果尚未验证。大纲现在逐页明确主要任务、首次展示材料和是否揭示答案；确认后先固定教材素材、版式及区域容量，再生成正文。直接展示和跟读页不生成答案。原有答案泄露、引用和真实排版门禁保留，首次生成时每页最多修复一次，其他页不重生成。旧大纲缺少逐页安排时先重新规划并再次确认；自动母版导入仍未实现。definitions/ 按当前 .gitignore 保持本地目录，部署/交付须携带完整模板包。

人工验收请新建任务，检查模板名称、默认主题、标题/正文、教材图片、装饰及页脚；编辑保存并刷新，演示中逐次检查封面四个入场、后退和答案显隐，最后导出到实际 PowerPoint/WPS 检查独立对象与显示效果。人工样本、截图和报告保存到 outputs/；UI 证据保存到 outputs/verification/。
