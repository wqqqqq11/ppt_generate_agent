# 命名模板与删除功能验收

近期改动附有未执行的回归用例。本轮未运行检查、测试、构建或真实模型生成；以下是待执行步骤，不代表已通过。

## 离线自动测试

在 backend 目录运行 `uv run --locked pytest tests/test_named_templates.py tests/test_template_deletion.py tests/test_rich_text.py tests/test_template_diagnostics.py tests/test_pptx_media.py tests/test_template_upload.py`。

测试不调用模型或原生渲染器，覆盖命名边界、非法对象、示例与容量记录、无需任务框、来源分配、目录只出现一次、自定义页数、逻辑删除幂等、租约失效及固定模板包保留。

这些测试不能替代原生渲染、实际教材生成或目标办公软件动画验收。

新增用例：`test_outline_performance.py`、`test_llm.py` 覆盖并发、共享容量、局部修复及模型参数；`test_web_transitions.py` 和 `frontend/tests/slide-transitions.test.ts` 覆盖切换与旧画布升级。

## 混合格式与后台日志

本轮仅编写以下实现与测试，未执行任何检查、测试、渲染或真实模型生成。

1. 使用第 2 页含彩色粗体 `Look: `、`Think: `、`Try: ` 和深灰色常规正文的正式模板。新代码部署后，由操作者对失败模板重新解析；旧扫描缓存会因 scannerVersion 变化重建，不复用缺少格式信息的缓存。
2. 确认绑定的文字 textCapacity.richText 记录段落、示例片段、原生 run 索引及格式摘要。混合段落不再触发 mixed_runs 拒绝，字符范围动画等现有限制继续有效。
3. 规划阶段 NativePageTeaching.textFormatting 逐区域分配原生格式。每段片段 text 拼接须与普通 teaching 字段经来源分配后的文字逐字一致，不能按示例长度机械切割或统一继承首片段。
4. 确认预检保存的 blueprint.regions[slotId].textFormatting 与最终填充一致；局部修复只修改目标区域的内容及格式。字号按片段最大有效值保守估算，再进行原生渲染。
5. 核对输出 PPTX：提示词保留彩色粗体，正文保留常规格式；对象 ID、几何、段落属性及动画关联保持；空格、中英文、换行没有丢失。
6. 构造无效 run 索引、漏空格或缺失格式分配，确认报错而不是默默丢字或统一样式；按原始示例试填时，保留已有 run 不重新分配。混合区域中统一格式段落可用 null，保留其段落默认样式。
7. 查看 worker 后台日志中的 template_validation_issue：每条底层原因单独记录 page_number、slide_id、object_id、object_name、slot_id、code、reason；修复重试和最终失败均有记录，不打印完整教材、示例或模型原始输出。原始页码与生成页码分开记录。
8. 网页直接改字仍遵循原有混合格式限制，本次不增加富文本编辑控件；正式视觉与动画以保存的 PPTX 及目标办公软件验收为准。

## 八页模板导入

1. 复制正式样本到 `outputs/template-samples/`，保留上传源文件。
2. 确认对象名称为 `替换文字_<用途>`、`替换图片_<用途>` 或 `固定_<用途>`；页面内有正式示例内容。
3. 上传后核对错误能定位到页码和对象；缺少名称、重复名称、声明与类型不符均应阻止启用。
4. 导入仅解析、绑定并生成原文件预览，不要求 report.sampleValidation；检查名称、semanticHint、example、readingOrder、textCapacity、animations 和 transition。
5. 固定背景和封面/尾页背景板只能是 keep，不得出现在教材图片槽位中；原始示例图片以包内 part、关系 ID、SHA-256 引用，绑定不重复存储图片字节。
6. 服务方在 PowerPoint/WPS 验收原模板；实际生成后核对字体、遮挡、图片、对象动画及页面切换。

## PPTX 大小与图片资源

本轮仅编写实现、测试及步骤，未运行检查、测试、构建、原生试填或真实模型生成。

1. 部署新代码后，上传超过原 50 MiB 的合法 PPTX。确认网页不拦截大小，上传接口不截断文件，模板进入后台处理。
2. `/api/native/config` 中 maxUploadBytes 为 null。旧环境变量 TEMPLATE_MAX_BYTES、NATIVE_PPTX_MAX_BYTES、PPTX_MAX_UNPACKED_BYTES 不生效，无需配置替代大小上限。
3. 使用较大模板导入并生成，确认派生文件不会按上传大小拒绝。空文件继续报 pptx_empty；结构、关系和异常压缩比例等问题分别报告原因。
4. 换图后检查派生 PPTX：仅用于被替换对象且不再被引用的旧图片关系及资源被清理；同页其他对象、页面背景或其他页面仍引用的图片必须保留。上传原文件字节保持不变。
5. 记录图片数量、输入/派生文件实际大小及原生渲染结果，报告放 outputs/reports/named-templates/，PPTX 样本放 outputs/template-samples/。

## 生成与编辑回归

1. 分别以 4、8、20 页生成，确认总页数准确；目录最多一次，循环仅复用正文，不复用封面/结束页。
2. 换用不同主题，确认示例只用于理解布局，没有将示例文本或背景中的装饰误作教材事实。
3. 检查纯标题封面、完全固定结束页及没有独立任务框的页面能合理规划；未绑定 task 时 prompt 为空，学生指令可放在 content。
4. 检查多文字框、三条以上反馈及四张以上图片的页面按实际容量规划，未被旧数量限制截断。
5. 测试大纲确认、生成、编辑、撤销重做、播放、保存、下载指定修订和重新生成。

6. 核对逐页请求并发上限、成功页保留、共享容量及局部写回，记录实际耗时与修复次数。默认清空源备注，不生成新备注，成品不残留旧模板页。
7. 已有课件无需重新生成即可补读切换设置、复用旧背景；覆盖自动换页及暂停、后台计时和减少动态效果。详见 [播放验收步骤](../outputs/verification/slide-transitions/manual-scenarios.txt)。

## 模板删除界面

1. 对等待、处理中、失败、取消及已启用模板分别打开删除弹窗。核对名称、影响说明和确认按钮。
2. 用 Tab/Shift+Tab 检查焦点限制在原生弹窗内；Escape 关闭，默认聚焦保留按钮。窄屏和长名称无溢出。
3. 删除中按钮禁用，关闭弹窗受限，有加载状态；模拟网络失败后原卡片仍在、错误可读、可重试。
4. 删除成功后模板从列表移除，刷新及 enabled=true 列表均不可见，详情/预览/重试/取消返回不可用。
5. 处理中删除后，旧任务回调不能重新启用；重复 DELETE 返回 204。
6. 删除前已创建的任务仍能加载固定包；已有课件的编辑、播放、保存、下载及重新生成可用。新任务不能再选中已删除模板。

截图保存到 `outputs/verification/named-templates/`，报告保存到 `outputs/reports/named-templates/`；样本 PPTX 保存到 `outputs/template-samples/`。不要覆盖业务数据或删除容器数据卷。
