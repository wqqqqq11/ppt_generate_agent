# 运行与维护

产品入口见 [README](../README.md)，当前行为见 [实现说明](IMPLEMENTATION.md)，模板制作见 [模板规范](TEMPLATE_SPEC.md)。以下命令供操作者按需执行，文档中的步骤不代表已经执行或通过。

## 环境与配置

应用使用 Python 3.12、FastAPI、PostgreSQL + pgvector、Redis/Celery 和 Vue。教材向量检索使用本地 Qwen3-VL-Embedding-2B；Compose 教材 Worker 需要 NVIDIA 容器 GPU 支持。原生预览依赖 LibreOffice Impress、Poppler 和中文字体；音视频探测、兼容转换及视频封面提取依赖 FFprobe/FFmpeg。

配置入口为根目录 `.env`；完整字段见 [.env.example](../.env.example)、[Settings](../backend/app/core/settings.py) 和 [Compose](../docker/compose.yaml)。保留已有 `.env`，不要用示例覆盖实际配置。

| 配置 | 用途 |
|---|---|
| `DATABASE_URL` / `REDIS_URL` | 宿主机 CLI 连接；容器使用对应的 `*_DOCKER` 配置 |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | OpenAI 兼容模型接口 |
| `LLM_TIMEOUT_SECONDS` / `GENERATION_LEASE_SECONDS` | Compose 默认 180 / 3600 秒；直接运行 Settings 默认 520 / 1500 秒 |
| `LLM_MAX_TOKENS` / `LLM_SCHEMA_RETRIES` | 默认输出预算 32768；结构错误额外重试 3 次，仍受剩余时间限制 |
| `OUTLINE_PAGE_CONCURRENCY` | 单任务逐页填写并发，默认 2，可设 1–4 |
| `LLM_STRICT_SCHEMA` / `LLM_FILLING_REASONING_EFFORT` | 严格结构化输出默认关闭；填写与修复的推理强度默认不指定，按模型接口能力设置 |
| `TEXTBOOK_IMAGE_MIN_SCORE` | 本地教材图片最低相似度，默认 `0.5` |
| `ASSET_MCP_URL` | 素材服务 Streamable HTTP 地址；当前约定为 `http://218.61.32.141:30900/mcp` |
| `ASSET_MCP_TIMEOUT_SECONDS` / `ASSET_MCP_TRUST_ENV` | 单次素材请求默认 60 秒；默认不读取环境代理 |
| `ASSET_POLL_SECONDS` / `ASSET_TASK_LEASE_SECONDS` / `ASSET_READ_RETRIES` | 默认轮询 10 秒、素材任务租约 240 秒、读取失败上限 12 次 |
| `NATIVE_RENDER_TIMEOUT_SECONDS` | 原生渲染默认 120 秒；工具位置可由 `NATIVE_SOFFICE` / `NATIVE_PDFTOPPM` 指定 |
| `NATIVE_FFMPEG` / `NATIVE_FFPROBE` / `NATIVE_MEDIA_TIMEOUT_SECONDS` | 媒体工具位置与处理超时，默认 `ffmpeg` / `ffprobe` / 60 秒 |
| `LIBRARY_HOST_DIR` / `TEXTBOOK_ASSETS_HOST_DIR` / `TEXTBOOK_MODELS_HOST_DIR` | 教材原件、已入库图片和模型的宿主机挂载来源 |
| `TEXTBOOK_GPU_DEVICE_ID` / `TEXTBOOK_EMBEDDING_PROFILE` | 教材 GPU 和指定向量 profile；Compose GPU 默认 0 |

前端依赖使用 `NPM_REGISTRY` 指定的镜像，默认 npmmirror；Debian 软件源默认清华镜像，安全更新默认官方源，分别可由 `DEBIAN_MIRROR`、`DEBIAN_SECURITY_MIRROR` 覆盖。Python 依赖仍按锁文件来源安装，不因这些配置自动改源。

代码打包在镜像中，源码变更需要重新构建；只重启容器不会带入本地修改。启动、日志及关闭命令见 README。生产环境的来源、主机和数据库约束以 Settings 校验为准。

## 教材与上传资料

教材放在 `LIBRARY_ROOT/<学科>/<年级>/<册次>/`，正文取自 PDF，清单声明的 Markdown 用于完整性核对。无图教材的 `manifest.json` 可写 `"entries": []`。在 `backend` 目录执行 `uv run --locked python -m app.cli textbook-images register --manifest ../library/english/grade-03/upper/manifest.json` 仅登记教材和单元，不加载向量模型或同步图片。已登记教材无需重复操作。

如需本地配图，以下命令使用 `models/Qwen3-VL-Embedding-2B/` 导入图片和检索，路径、单元和查询按实际资料调整。

```powershell
# 共享 GPU 时，先释放教材 Worker 占用
docker compose --env-file .env -f docker/compose.yaml --profile app stop textbook-worker

Set-Location backend
$manifest = '../library/english/grade-03/upper/manifest.json'
uv run --locked --group image-embedding python -m app.cli textbook-images import --manifest $manifest
uv run --locked --group image-embedding python -m app.cli textbook-images search --manifest $manifest --unit unit-01 --query '学生互相介绍姓名'

Set-Location ..
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --wait textbook-worker
```

入库可用 `--unit` 限定单元；相同资产与 profile 的向量可复用。检索限定本轮单元和固定资产范围，不跨单元兜底。修改宿主机 `DATA_ROOT` 时同步调整图片挂载，向量不能代替图片原件。

资料上传支持 DOCX、文本型 PDF、UTF-8 TXT、Markdown，默认上限 10 MiB；与 PPTX 模板上传的大小策略不同。解析不提供 OCR；PDF 最多 30 页，整体最多 600 块、12 张图片及 10 万字。`needs_review` 资料需明确接受部分结果；每轮最多 3 份、合计 24000 字。教材选择与自由需求/资料 ID 的组合限制由接口校验。

任务固定正文、原件指纹、图片范围及向量 profile。上传图片使用真实 `imageBlockId`；引用对应本轮 `blockId` 和逐字原文，严格模式的知识讲解页要求引用。教学事实、引用支持关系和素材使用权需人工核对。

## 素材服务约定

应用确认大纲后自动提交异步素材任务，不要求用户逐项确认素材。服务端负责排队，应用分开执行提交、状态查询和结果取回；长时间排队不占用整份课件的生成租约。实际工具定义会在连接时读取和校验，本节记录应用依赖的约定，不提供服务端部署操作。

| 工具 | 应用使用的参数与限制 |
|---|---|
| `generate_image` | `prompt`、`size`、`seed`；按模板比例计算尺寸，总面积至少 2048×2048 |
| `generate_music` | `lyrics`、`style`、`max_new_tokens`、`seed`；应用只规划带完整歌词的教学歌曲，目标 1–360 秒，按每秒 25 token 设置预算 |
| `generate_video` | `description`、`soundscape`、`music`、`duration`、`aspect_ratio`、`short_edge`、`seed`；目标 4–15 秒，应用使用短边 768 |
| `get_job_status` | `job_id`；远端状态为 queued / processing / completed / failed |
| `get_job_result` | `job_id`、`include_content`；按实际定义请求内联内容，兼容旧服务公布的 `inline` 参数 |

动态音频不安排纯音乐、无歌词伴奏、TTS、发音示范录音、朗读、对白或音效。`generate_music` 不是语音接口，不能用占位歌词或纯音乐标记代替实际歌词；旧的 `ASSET_MUSIC_INSTRUMENTAL_LYRICS` 配置不再参与当前提交。

视频服务支持 `auto`、`21:9`、`16:9`、`4:3`、`1:1`、`3:4`、`9:16`。应用按模板视频区域选择最接近的明确比例，例如 `140:79 → 16:9`，不改变 PPTX 对象的位置和尺寸。当前规划的视频配乐参数使用 `N/A`，不承诺逐字对白。

服务默认对不超过 50MB 的文件提供 `content_b64`；实际以内联返回及服务配置为准。仅返回服务器本地 `path` 时，该路径不等于应用可访问的下载地址。当前没有共享目录映射或已确认的大文件下载接口；应用保留任务 ID 并报告取回阻塞，不编造下载接口。

## 取消、恢复与排障

课件取消后保留大纲、规划检查点、素材任务和已取回产物。网页“继续生成”创建后续任务，原任务保持取消状态：未确认大纲仍需确认；已确认大纲复用原素材任务；部分规划从已有检查点继续。重复继续请求返回同一后续任务。成功课件重新生成则创建独立课件，保留原修订和人工编辑。

| 现象 | 处理原则 |
|---|---|
| 模板未启用 | 查看 `template_validation_issue` 的原始页码、对象 ID/名称、槽位和具体错误；修正源模板或明确的解析问题，不直接改绑定指纹 |
| 素材尚未取得可靠响应 | 查看任务错误中的请求阶段、错误类型、耗时及 HTTP 状态；区分初始化/工具发现失败和生成提交不明确，不凭当前代理状态推断历史失败 |
| `submission_unknown` | 先由服务方确认是否已接单；取得可靠 `job_id` 后关联原任务，不能盲目重复提交 |
| queued / processing 时间较长 | 继续查询原 ID，核对远端状态与队列位置；不因等待时间长而新建生成请求 |
| 已知任务 failed | 保留原错误和历史，只有明确重新生成才提交新一轮；读取或取回失败继续使用原 ID |
| `fetch_blocked` 或只有服务器路径 | 重新取回原产物或补齐双方确认的获取方式，不重新生成同一素材 |
| 旧纯音乐需求被阻止 | 重新规划符合教学目标的歌曲或不使用可选音频对象，不自动补歌词或改成朗读 |
| 旧视频比例不合法 | 未提交且无活动租约的任务可关联到修正参数后的任务，保留原记录；已提交或结果不明确的任务不自动重发 |

素材任务保存请求指纹、实际提交参数、远端 ID、进度、错误、产物指纹及各轮历史。提交、排队、生成、取回耗时分别记录；服务未提供的时间显示缺失，不能用本地等待时间冒充生成时间。取消课件不会假定远端任务已经取消，已提交任务仍可完成并保存结果。

## 数据与备份

本机 `DATA_ROOT` 默认是项目 `var/`；Compose 使用 `app_data` 挂到 `/app/var`，不直接对应 Windows 项目目录。

| 数据位置 | 内容 |
|---|---|
| `data/native-templates/<id>/` | 上传原件、识别诊断、不可变 `template.pptx + bindings.json` 包 |
| `data/native-decks/<id>/objects/<sha>/` | 不可变课件文件和修订依据 |
| `data/generations/<id>/` | 大纲、校验输入、逐页结果和诊断 |
| `data/asset-tasks/<id>/` | 素材提交检查点；远端 ID 与进度同时保存在数据库 |
| `data/assets/` / `data/native-media/` | 受管素材原件、兼容转换结果和视频封面 |
| `data/native-previews/` / `data/native-web/` / `data/native-web-media/` | 原生预览和网页派生缓存 |
| `data/materials/` / `data/sources/textbooks/` | 上传资料和教材快照 |
| `tmp/staging/` / `tmp/locks/` | 文件发布暂存与进程锁 |

PostgreSQL 保存模板、生成任务、素材任务及关联、资产、课件与修订、教材索引和工作空间状态。`postgres_data`、`redis_data` 为持久卷；教材、模型和已入库图片采用宿主机只读挂载。备份同时保留数据库、运行卷、教材和图片原件，不能只备份 PPTX 或向量。

普通关闭与重建保留命名卷；不要用删除数据卷的方式修复应用错误。不可通过手工替换受管文件或仅修改哈希变更在途输入。日志写标准输出，Compose 默认每文件 10MB、保留 3 份；模型诊断限量保存，不保证每个失败阶段都有完整中间产物。

## 修改后的核对重点

以下为可重复的核对范围，按变更选取并记录实际结果，不是通过记录，也不要求每次运行所有项目。

| 范围 | 关键证据 |
|---|---|
| 模板 | 命名与类型错误定位到原页和对象；固定内容保留；音视频资源、封面、播放关联被记录；失败不启用 |
| 大纲 | 选择无图单元，切换 3 / 8 / 21 页模板核对默认页数，手动修改后重开记录核对页数。确认前缺图待生成，确认后按需生成。核对正文复用、知识点、素材绑定、完整歌词和局部修复 |
| 原生课件 | 混合格式、空格换行、图片适配、真实音视频嵌入、固定资源与动画保持；PowerPoint/WPS 实际打开和播放 |
| 任务 | 确认、取消后继续、重复请求、远端 ID 恢复、成功产物复用；提交不明确时不重复生成 |
| 网页与历史 | 编辑、撤销重做、保存冲突、历史恢复和指定修订下载；对象步骤、媒体结束、切页、自动换页、后台暂停与离页停止 |
| 删除与异常状态 | 模板删除不影响固定输入及旧课件，旧 Worker 不能复活模板；空数据、失败、窄屏、键盘及加载状态可用 |

已有回归用例位于 [backend/tests](../backend/tests/) 和 [frontend/tests](../frontend/tests/)，不替代原生渲染、真实服务和办公软件兼容性核对。证据统一放 `outputs/`，UI 截图放 `outputs/verification/`，样本放 `outputs/template-samples/`，报告放 `outputs/reports/`。
