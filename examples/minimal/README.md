# 装置与数据图的最小合成接口

FT-01、P-01、R-01、W-01、C-01 及其端口、步骤均是**虚构接口材料**。`measurements.csv` 只有四行明确标注为合成的接口值；它用于检查 CSV 行/列、分组及 SD 误差读取，不是实验测量或设备工作条件。本公告中的装置示例不可用于实际装配。

## 输入与修改

- `sources.txt`：设备及端口、步骤、区域、介质/方向、中文名称和 CSV 性质的声明。
- `measurements.csv`：`phase,time_h,rate,sd` 两列分组、两个时间点，实际四行。
- `model.json`：引用上述源的中文标签初始布局，含一个真实 CSV 数据集及 `error_kind: sd`。
- `edits.json`：把初始中文节点名改为同源的 `Pump P-01`、改变节点填充，并把整个 `transports` 类型改为统一颜色。

初始中文布局已给该节点所需字形高度；随后从中文改为较短的英文名可以有界编辑。其他未适配的标签/字号仍可能合理拒绝固定框修改，需要模型重排。所有未触碰节点、端口、步骤、方向及图表保持原内容。

## 从 Skill 根执行

```bash
WORK="$(mktemp -d)"
python scripts/source_index.py \
  --input examples/minimal/sources.txt \
  --input examples/minimal/measurements.csv \
  --out "$WORK/source-index.json"
python scripts/init_result.py \
  --case examples/minimal/case.json --output "$WORK/output"
python scripts/model_check.py examples/minimal/model.json \
  --index "$WORK/source-index.json" --out "$WORK/model-check.json"
python scripts/make_schematic.py examples/minimal/model.json \
  --source-index "$WORK/source-index.json" \
  --out "$WORK/figure.svg" --report "$WORK/layout.json"
python scripts/edit_svg.py \
  --svg "$WORK/figure.svg" --model examples/minimal/model.json \
  --edits examples/minimal/edits.json --out "$WORK/final.svg" \
  --model-out "$WORK/final-model.json" --report "$WORK/edit-report.json"
python scripts/model_check.py "$WORK/final-model.json" \
  --index "$WORK/source-index.json" --out "$WORK/final-model-check.json"
python scripts/verify_svg.py "$WORK/final-model.json" \
  --svg "$WORK/final.svg" --source-index "$WORK/source-index.json" \
  --out "$WORK/final-svg-check.json"
python scripts/export_svg.py \
  --svg "$WORK/final.svg" --model "$WORK/final-model.json" \
  --source-index "$WORK/source-index.json" \
  --verification "$WORK/final-svg-check.json" \
  --out "$WORK/output" --png --pdf
```

`output/` 提供一个已实际渲染的合成示例 SVG、最终模型、300-dpi PNG 与 PDF。它们是接口演示，不是下一次运行的陈旧缓存或现成结果证明；新运行应按新任务路径重建。

## 实际视觉检查与结果汇总

先看当前 PNG 和 PDF（可单独栅格化本 PDF 的物理页再查看），写 `experimental-apparatus-visual-review/v1`，其中真实记录当前工件路径、SHA、具体观察、`issues` 及 `svg_sha256`。没有实际看图时，保留未决结果。

```bash
python scripts/review_figure.py \
  --export "$WORK/output/export_report.json" \
  --review "$WORK/visual-observation.json" \
  --out "$WORK/visual-review-validation.json"
python scripts/finalize_result.py \
  --case examples/minimal/case.json --result "$WORK/output/result.json" \
  --model "$WORK/final-model.json" --source-index "$WORK/source-index.json" \
  --model-check "$WORK/final-model-check.json" \
  --verification "$WORK/final-svg-check.json" \
  --export-report "$WORK/output/export_report.json" \
  --editable-svg "$WORK/final.svg" --edit-report "$WORK/edit-report.json" \
  --visual-review "$WORK/visual-review-validation.json"
python scripts/check_result.py \
  --case examples/minimal/case.json --result "$WORK/output/result.json" \
  --out "$WORK/output/result-check.json"
```

若修改步骤、端口、介质、拓扑或方向，必须更新结构化模型并重绘；不能只移动 SVG 箭头。若 CSV 变化，必须重新索引、更新实际哈希/引文并重新查看图表。

## 九项快速回归

```bash
python scripts/self_test.py -v
```

公共测试覆盖错误引文/哈希、步骤/方向/端口、篡改路径、穿越、固定框溢出、类型级配色、真实导出、陈旧伴件、源观察和生物区域。未由脚本代替 Agent 做视觉证明；这些接口测试不是平台成绩。
