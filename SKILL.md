---
name: experimental-apparatus-roadmap
description: Create or locally edit source-bound experimental apparatus, process-flow, and research-roadmap figures from actual papers, methods, parts lists, figure source images and data files, with evidenced equipment ports, numbered steps, flow directions, native CSV-backed charts, layered SVG, source-preserving edits, and real PDF/PNG export. Do not use for academic slide decks or to infer unreported experimental connections, operating conditions or physical safety.
---

# Experimental apparatus and technical-route figures

把实际任务、方法和源材料映射为可编辑、可回读、可复核的装置图、技术路线图或有明确来源的生物机制接口图。核心模型仍是 `experimental-apparatus-route/v1`。本 Skill 不生成固定案例答案，不把模板当成实验设计，也不把自动检查等同于科学正确性。

## 边界与触发

适用于装置清单、装配段落、工艺流程、研究阶段、图稿工作单、可辨认的源图定稿、真实数据可视化，以及有依据的局部修改。不负责实验安全评价、装置选型、未报道参数补全或物理可行性证明。纯步骤先后用 `precedes`，不得据此虚构管线、物质交换或物理端口。

同一型号的多个设备必须保留独立 ID。生物区域、基因/蛋白名称和因果符号仅在材料支持时使用；膜定位不能自动排除膜蛋白。无实际结构化数据、量纲和字段映射时，不生成装饰曲线或杜撰测量值。

## 正式评测顺序

### 1. 读取工作单，先保留类型正确的可失败结果

题库安装目录通常为 `/skills/weekly-skill`；输入是 `/input/case.json`、`task.md` 及其中实际列出的材料。不要预设论文、图号、CSV 列名或操作答案。中间文件放 `/app/work`，最终结果放 `/app/output`。

```bash
python /skills/weekly-skill/scripts/init_result.py \
  --case /input/case.json --output /app/output
python /skills/weekly-skill/scripts/source_index.py --check-env
```

`init_result.py` 保留 `case.output_contract` 的全部原始键和字段类型。若已有可交付输出但未完成复核，用 `fail_result.py --case … --output … --stage … --code … --message …` 写下真实失败。环境检查中 `cairosvg: false` 只表示将尝试真实后备后端，不表示导出可以随意省略。若环境检查报告缺必要依赖且任务授权安装，使用隔离环境；后续 Python 命令保持在激活后的环境中：

```bash
python -m venv /app/work/venv
. /app/work/venv/bin/activate
python -m pip install -r /skills/weekly-skill/requirements.txt
```

Poppler、LibreOffice 和 Fontconfig 是系统命令，单靠上述 Python 依赖不能安装；不可用时记录真实缺失和后备情况。不要修改宿主系统或任务资源目录，也不要把临时 Python 包装好后继续用不满足依赖的系统解释器。

### 2. 指定科学材料并建立源索引

先按 `case/task/workorder` 区分控制材料与科学材料。可重复给出明确文件：

```bash
python /skills/weekly-skill/scripts/source_index.py \
  --input /input/论文.pdf \
  --input /input/figure-data.csv \
  --out /app/work/source-index.json
```

若必须扫描整个目录，索引会标记 `source_selection_status=review_required`。Agent 审阅后编写 `/app/work/source_manifest.json`，以非空 `sources: ["论文.pdf", "figure-data.csv"]` 或 `{path,role}` 条目选定源，再增加 `--manifest /app/work/source_manifest.json` 重新执行。**任务、case、workorder 不应作为科学引文来源。**

索引读取 PDF 物理页/文本行，记录源文件 SHA-256、抽取器和 `content_extraction_sha256`。没有文本层的 PDF 页、PNG/JPEG 等位图只记录哈希并不算读懂了内容。需要源图时：

```bash
python /skills/weekly-skill/scripts/source_preview.py \
  --index /app/work/source-index.json --source /input/扫描论文.pdf --page 1 \
  --dpi 180 --out /app/work/source-page-1.png --report /app/work/source-preview.json
```

使用实际图像工具查看该页或原生图像，然后**由 Agent 亲自编写** `experimental-apparatus-source-observation/v1` 原始观察：包含 `reviewer: agent`、`performed: true`、源路径/哈希、物理页、预览路径/哈希、非空逐字 `observations[].quote` 和 `issues` 数组。PDF 另需 `preview_report`；原生图像的预览必须是当前同一图像。

```bash
python /skills/weekly-skill/scripts/source_review.py \
  --index /app/work/source-index.json \
  --review /app/work/source-observation.json \
  --out /app/work/reviewed-source-index.json
```

工具只绑定当前文件、页号、预览和已有观察，不代替 Agent 看图、不做 OCR 识别保证或因果推断。若文字层无法支持某引文，模型检查可从相同页/哈希的已绑定观察读取逐字引文。观察有不清晰或未决事项时，相应引文不能进入 `complete`。

### 3. 根据材料构建 `experimental-apparatus-route/v1`

完整字段见 [references/model-schema.md](references/model-schema.md)。必需顶层键为 `case_id`、`title`、`sources`、`entities`、`relations`，并保留相应 `schema_version`。`case_id` 必须来自当前 case。

- `entities[]`：独立 `id`、材料支持的 `label/kind`、可选正整数 `step`、证据和样式。断号按材料保留，不按布局重新编号。
- `ports[]`：设备内唯一 ID、`side`、`0<offset<1`、有依据的 `direction` 和证据。侧向是图面约束，不是安装方位证明。
- `relations[]`：源/目标、类型、方向、介质、标签和证据。`transports/controls` 必须有真实两端端口；`reverse` 的端口对应**有效语义端点**。`precedes` 不发明物理连接；`binds` 通常是无向结合，不应一律画激活箭头。
- `regions/localizations/groups`：按材料表达区室、阶段和组件归属。`kind: membrane` 使用 `placement: membrane`，其他区域使用 `inside`。一个 SVG 实体只占一个区域，来源中的不同分子状态需独立 ID。
- `datasets/charts`：字段级映射真实 CSV 行。`select_rows` 是非空物理 CSV 行号；`series_by` 必须是实际 CSV 列名（如 `phase`），不是渲染别名。`error_kind` 明确区分 `none/sd/sem/ci95/absolute_interval/range/unspecified`。禁用 NaN/Inf、静默零填充、无声明聚合和拟合。

每个实体、端口、关系、区域、分组和数据集都要有 `{source, locator, quote}`。定位符为 `文件#page=N` 或 `文本#line=N-M`。引文通过只表明对应原文确实被读取，**不自动证明实体理解、关系方向或科学含义**。

### 4. 检查模型、生成 SVG，再独立回读

```bash
python /skills/weekly-skill/scripts/model_check.py /app/work/model.json \
  --index /app/work/reviewed-source-index.json --out /app/work/model-check.json
python /skills/weekly-skill/scripts/make_schematic.py /app/work/model.json \
  --source-index /app/work/reviewed-source-index.json \
  --out /app/work/figure.svg --report /app/work/figure-layout.json
python /skills/weekly-skill/scripts/verify_svg.py /app/work/model.json \
  --svg /app/work/figure.svg --source-index /app/work/reviewed-source-index.json \
  --out /app/work/svg-check.json
```

SVG 图层包含 `regions/groups/relations/entities/datasets/charts/legend`，可编辑文字不被整幅位图替代。`data-model-sha256` 绑定规范化模型哈希；字形、族群、字体变体和实际文字边界都有回读信息。检查覆盖端口/路径端点、有效方向、无关设备穿越、区域/分组包含、重叠与画布边界、箭头/连线/图例颜色、图表数据点及误差范围。曲线、多达路径和区域交接仍要求实际像素审查；这里不宣称支持任意自由曲线、CAD 或复杂立体剖视的自动验证。

缺少字形、错误源哈希、图表字段不匹配、非真实导出等应保留失败，不能通过改写扩展名、降低可读性或关闭检查解决。

### 5. 仅执行有依据、受保护的局部编辑

`edit_svg.py` 支持 `set_node_label`、`set_fill`、`set_stroke`、`set_font_size`。每项列明 `reason`；名称变化必须有新 `evidence`。步骤、端口、介质、拓扑、方向、区域或数据源变化必须先改模型再重绘。

```bash
python /skills/weekly-skill/scripts/edit_svg.py \
  --svg /app/work/figure.svg --model /app/work/model.json \
  --edits /app/work/edits.json --out /app/work/final.svg \
  --model-out /app/work/final-model.json --report /app/work/edit-report.json
python /skills/weekly-skill/scripts/model_check.py /app/work/final-model.json \
  --index /app/work/reviewed-source-index.json --out /app/work/final-model-check.json
python /skills/weekly-skill/scripts/verify_svg.py /app/work/final-model.json \
  --svg /app/work/final.svg --source-index /app/work/reviewed-source-index.json \
  --out /app/work/final-svg-check.json
```

编辑器要求当前模型/SVG/案例哈希绑定，只更新目标对象及必要的图例/字体审计。`set_stroke` 是**关系类型级操作**：同类型全部连线、箭头和图例统一变色，记录全部受影响关系。若标签或大字号在固定框内无法容纳，应要求全局重排，不能截断、缩小到不可读或让文字溢出。

### 6. 导出真实 PDF/PNG，逐幅查看当前版本

```bash
python /skills/weekly-skill/scripts/export_svg.py \
  --svg /app/work/final.svg --model /app/work/final-model.json \
  --source-index /app/work/reviewed-source-index.json \
  --verification /app/work/final-svg-check.json \
  --out /app/output --png --pdf
```

导出绑定当前 SVG、模型、索引和验证报告。陈旧验证不允许签字型复用。缓存重用需要匹配当前输入、验证和产物；不存在 mtime 通过即可复用旧位图的规则。检查 PNG 签名、CRC/zlib、尺寸和 300-dpi pHYs，以及 PDF 页数、尺寸和字体嵌入结果。实际后端可能是 CairoSVG，或 LibreOffice→PDF→Poppler PNG，报告必须保留真实返回码。

必须实际查看目前的 PNG 和 PDF。PDF 可通过本次 PDF 的独立栅格化页查看，不声称看过栅格就等于直接打开 PDF。检查文字、箭头、抑制端点、回流、图例、中文/公式、图表点与误差线，记录未决问题。

### 7. 写入实际观察并完成原契约

只有 Agent 看过当前成品后，才写 `experimental-apparatus-visual-review/v1`，其中 `performed/observed` 为真正的布尔值 `true`。每项含当前工件路径、SHA-256、具体 `observations` 和 `issues`；根 `svg_sha256` 必须等于导出时当前 SVG。

```bash
python /skills/weekly-skill/scripts/review_figure.py \
  --export /app/output/export_report.json \
  --review /app/work/visual-observation.json \
  --out /app/work/visual-review-validation.json
python /skills/weekly-skill/scripts/finalize_result.py \
  --case /input/case.json --result /app/output/result.json \
  --model /app/work/final-model.json \
  --source-index /app/work/reviewed-source-index.json \
  --model-check /app/work/final-model-check.json \
  --verification /app/work/final-svg-check.json \
  --export-report /app/output/export_report.json \
  --editable-svg /app/work/final.svg \
  --edit-report /app/work/edit-report.json \
  --visual-review /app/work/visual-review-validation.json
python /skills/weekly-skill/scripts/check_result.py \
  --case /input/case.json --result /app/output/result.json \
  --out /app/output/result-check.json
```

源图或成品观察的非空未决 `issues`、原字段未解决、哈希/文件路径不一致、导出失败、未知端口方向或未完成预览均保留 `partial` 和原因。不要把警告改成通过、把缺失数值写成 0、将数组改对象，或声称技术检查已证明实验正确。

## 失败处理

- 来源缺失、扫描页不清、参数未知：记录并保持可复核空缺，不用常识补造。
- 型号相同：保留独立实体 ID，不按 label 合并数量。
- 端口或介质有歧义：停止相应强断言，不以“几何上可连接”代替证据。
- 反向关系：交换有效语义端点并同步端口，不只翻转装饰箭头。
- 连线穿设备或交叉文字：调整模型中的真实路由/布局后重新生成、回读和看图。
- 依赖、字体、转换器或契约类型失败：保留实际错误和可运行替代，不把手写文件名或 1×1 PNG 记为成功。
- 使用曲面、特殊生物标记或任意拓扑但超出当前验证范围：明确限制并实际复核，不得声称全面支持。

## 合成示例与参考资料

`examples/minimal` 含虚构设备、回流、控制、真实读取的四行 CSV 和声明误差；`examples/biological-interface` 是通用虚构的膜/区室及符号接口。二者都不是正式案例、论文图或实测结果。

```bash
cd /skills/weekly-skill
python scripts/self_test.py -v
```

当前九项回归覆盖模型/引文/源哈希、真实导出与陈旧带件拒绝、固定框编辑、端口篡改、路径穿越、中文与类型级颜色、图表数据和生物区域接口。自测通过不是官方成绩，且仍须对每次正式输出单独观察。

- [模型、数据图和生物区域字段](references/model-schema.md)
- [输出契约、观察与完成条件](references/output-contract.md)
- [维护、验证和公开复用](references/maintenance.md)
- [关系符号与图例约定](symbols/symbols.json)
