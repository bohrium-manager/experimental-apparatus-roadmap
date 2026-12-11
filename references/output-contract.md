# 输出契约、观察与完成条件

实际 `/input/case.json` 中的 `output_contract` 是输出键和类型的唯一事实来源。不能用 Skill 的默认字段替换它，也不能因脚本原名不一致而删除、重命名原始字段。

## 1. 原始键和类型必须保留

`init_result.py --case CASE --output OUTPUT` 先创建 scaffold。它解析平面的字段/类型映射、字段说明数组及程序实际支持的 JSON Schema 子集，并保留全部原始字段。遇到不支持的 `$ref`、复杂聚合或无法表示的约束，应记录到 `unsupported_contract_features` 并保留可失败状态，不宣称实现了任意 JSON Schema 求值。

下列是默认接口的**语义映射**，并非允许改写实际契约：

| 语义 | 默认字段 | 实际内容 |
|---|---|---|
| 案例身份 | `case_id` | 当前 case 的原 ID，与最终模型一致 |
| 状态 | `status` | 当前契约允许的完成、进行或部分/失败词 |
| 可编辑源 | `editable_source` | 最终 SVG、更新后的模型、层次、当前文件/规范哈希和导出伴件 |
| 导出文件 | `export_artifact` | 实际 SVG/PDF/PNG 路径、大小、哈希、尺寸/DPI、后端及检查结果 |
| 内容映射 | `content_map` | entity kind/step、端口、有效方向、介质、路由、关系模型及真实数据图表摘要 |
| 检查 | `compliance_checks` | 当前模型、SVG、编辑、导出、观察和结果复核，不是一块手写的 `ok:true` |
| 异常 | `exceptions` | 未知参数、未决路由、字体/后端替代和实际失败；不删除不利结果 |
| 来源 | `sources` | 本轮实际读取并核验的来源、版本、抽取和观察绑定 |
| 不确定性 | `uncertainty` | 模型未知项、实际警告和未决观察问题 |
| 修改 | `change_records` | 真实初始化、失败、局部编辑和最终汇总记录，不补写不存在的迭代 |
| 缺失原因 | `null_reasons` | 空缺为什么未解决、哪些原字段仍需原生 Agent 判断 |

输出可以是字符串、数值、布尔、对象或数组，均以 case 的声明为准。使用对象承载的结构不得擅自改成数组，反之亦然。缺失 sci_entity 数值、观测次数、CSV 字段、统计误差等均不得补 `0`；未知版本保留 `null` 和原因。数值为 0 只有在其确实是材料值时才正确。

基本状态值可以是字符串、对象、数组、布尔或枚举，但最终必须由原始契约表示。Status value 与类型仍须一致；不能用原生内部 `ok:true` 覆盖强制要求为 `false` 的失败状态，也不能创造一个原状态枚举不存在的“完成”词。

## 2. 输出目录与绑定对象

典型目录：

```text
/app/output/
  result.json
  result-check.json
  figure.svg
  final-model.json
  source_index.json
  final-svg-check.json
  figure.pdf
  figure_300dpi.png
  export_report.json
```

真实名称以导出的 `editable_sources_and_companions` 和各 artifact 记录为准。结果 JSON、最终可编辑源和导出文件必须属于同一当前交付目录与同一版本。SVG 记录 `data-model-sha256`；当前模型既有文件字节哈希，也有规范化模型哈希。最终编辑后 SVG 与模型必须同步，不能把 pre-edit 验证报告当成 edit-final 的报告。

源证据、模型和 SVG 的哈希分别回答不同问题：文件是否当前、科学映射是否被明确声明、生成图是否对应声明。哈希不证明科学判断或实验可操作性。

## 3. 编辑与导出

### 有依据的源保留编辑

编辑报告记录各操作、目标、理由和涉及对象；命名改变还要有实际证据。未触及节点、关系、区域、组、图表和字形审计应保留，必要更新的模型哈希、关系类型箭头/图例和字体审计应明确列出。

`set_stroke` 为关系类型级更新，所以一个类型内所有相关边、箭头和图例必须相同；不得只改一条线制造同一符号含义下的两种颜色。固定框不合适的标签或大字号应重排，不能破坏文字边界。任何失败写入都必须诚实地留在 partial 或 report，而不删除错误。

### 真实导出及缓存

每次用**编辑后的实际 SVG**以及当前 model/source-index/verification 导出。`export_svg.py` 独立确认源文件和伴件路径/哈希、真实 artifact 内容及 PDF/PNG 细节。可靠检查包括：

- PNG 文件签名、实际尺寸、IHDR/IEND、IDAT zlib 与像素扫描行、CRC 及约 300 dpi 的 pHYs；
- PDF 签名、页数、页面几何尺寸、内容存在、与当前 SVG 的绑定，以及可用 `pdffonts` 时的嵌入检查；
- 实际 backend、命令、返回码和失败信息。回退可运行但不可用时不允许冒称 CairoSVG 或已成功输出。

mtime 只是环境信息，**不能单独授权缓存重用**。缓存只有在输入、验证、相关源和工件当前哈希匹配且独立检查通过时才成立。再次编辑、缺失或替换验证、源文件变化后，旧 SVG/报告/PNG 的匹配关系必须重新建立。

## 4. 两类 Agent 观察

### 源材料观察

用于扫描 PDF 或位图无文本层、文本无法表达符号/字段等情况。`source_preview.py` 负责真实 PDF 物理页栅格化及元数据，不读图、不生成标签。Agent 实际看图后编写原始观察，再由 `source_review.py` 校验并写回索引。

输入包括：

```json
{
  "schema_version": "experimental-apparatus-source-observation/v1",
  "reviewer": "agent",
  "performed": true,
  "source_path": "实际索引中的路径",
  "source_sha256": "当前来源SHA-256",
  "locator": "来源路径#page=1",
  "preview": {"path":"当前源图或PDF渲染页", "sha256":"当前预览SHA-256"},
  "preview_report": "PDF的source_preview报告；原生位图无需此类报告",
  "observations": [{"quote":"实际读到的原文字符"}],
  "issues": []
}
```

必须为每个具体定位写出观察；工具不会把大概的页描述变成证据。`source_review.py` 要求观察字段真实存在，再保存原观察哈希、源/页/预览绑定和问题。观察保持 Agent 原话，不对科学关系作自动打分。

### 成品 PNG/PDF 观察

`review_figure.py` 不生成观察，也不实际看图。只有在 Agent 查看过当前 PNG、PDF 或其本次 PDF 的真实栅格页后，才写 `experimental-apparatus-visual-review/v1`。每个导出工件需要：

```json
{
  "path": "当前实际工件路径",
  "sha256": "当前实际工件SHA-256",
  "observed": true,
  "observations": ["针对本图可读文字、路径和边界的具体观察"],
  "issues": []
}
```

根对象写明 `schema_version`、`reviewer: agent`、`performed: true`、`svg_sha256` 和 `artifacts`。PDF 使用栅格页时，应在观察文本中如实说明，不把 PDF 栅格页当成了一个额外独立实验来源。多个运行或重复评测各自重新检查，不能套用一个先前 PNG/PDF 的观察哈希。

`review_figure.py` 生成 `experimental-apparatus-visual-review-validation/v1`，保存当前 SVG、原观察路径/哈希、已绑定的工件和观察。它只证明这些技术及声明绑定关系成立；图像是否有意义、科学内容是否正确仍是 Agent 的任务。

## 5. `complete` 与 `partial`

`complete` 需要同时满足：

- 原契约字段存在、可表示，类型与约束符合当前 case；未有未解决原字段/不支持 schema 的掩盖；
- 当前模型/源证据、SVG 几何、必要的源保留编辑、导出和字体/数据检查通过；
- 原 CSV 行/列数据、误差类型和读回相互一致；
- 当前 model/SVG/source-index/verification/export/result 和各伴件路径及哈希匹配；
- Agent 实际观察当前 PNG 和 PDF，并生成当前原始观察及验证；
- 观察记录中的未决 `issues` 为空，所有 [model-check 的 `completion_blockers`] 为空。

源图证据使用 Agent 观察时，该源页未决问题进入完成阻断。成品任一 PNG/PDF 的未决问题也使最终结果为 `partial`，不能只放进 `uncertainty` 就报告完成。未知端口方向、源不能复核、颜色/图例不一致、原 SVG/报告/PNG 陈旧等同样必须阻断。

`check_result.py` 重新读取 case、结果、当前工件及报告并复核门禁，不能通过修改 `status`、`compliance_checks.ok` 或复制旧 report 来完成。

`partial` 不是丢弃全部成果：保留已实际生成的文件、经过验证的部分和失败原因。没有权限安装依赖、缺必要数据或无法实际查看时，使用 `fail_result.py` 或汇总门禁表明确切原因。错误日志、未观测状态和源内容不可读都不能安全地被合并成 `complete`。

技术完整性与科学正确性是两个层次。脚本不会依据语法通过自动给出实验、因果机制、可读性保障的普适结论，也不会生成官方分数。
