# 通用生物区域与符号接口（合成）

这是虚构的接口示例，不是具体论文、`figure03` 或真实机制结论。它用于在**不改变 `experimental-apparatus-route/v1` 身份**的前提下验证：

- `protein`、`gene`、`small_molecule` 等显式 `kind`；
- `compartment` 与 `membrane` 区域，及 `placement: membrane` 的跨膜实体；
- 基因标签斜体，无向 `binds` 线，`activates` 箭头与 `inhibits` 抑制端点；
- 基因—激酶的反馈对分离曲线，避免遮挡节点和标签；
- 中文区室/膜/胞外文字、图例和真实导出。

## 运行

```bash
WORK="$(mktemp -d)"
python scripts/source_index.py \
  --input examples/biological-interface/sources.txt \
  --out "$WORK/source-index.json"
python scripts/model_check.py examples/biological-interface/model.json \
  --index "$WORK/source-index.json" --out "$WORK/model-check.json"
python scripts/make_schematic.py examples/biological-interface/model.json \
  --source-index "$WORK/source-index.json" \
  --out "$WORK/figure.svg" --report "$WORK/layout.json"
python scripts/verify_svg.py examples/biological-interface/model.json \
  --svg "$WORK/figure.svg" --source-index "$WORK/source-index.json" \
  --out "$WORK/svg-check.json"
python scripts/export_svg.py \
  --svg "$WORK/figure.svg" --model examples/biological-interface/model.json \
  --source-index "$WORK/source-index.json" \
  --verification "$WORK/svg-check.json" \
  --out "$WORK/output" --png --pdf
```

`output/` 同样只提供实际渲染的合成演示文件。没有 CSV 时本例不生成装饰性数值图，也不把机制箭头转换为有物理端口的装置管线。

实际任务若引用某份论文图、扫描页或位图，必须读当前任务材料、建立该材料的源索引及实际 Agent 观察，不从此示例复制标签、方向或生物学事实。符号难以辨认、膜定位或因果方向不明时保留问题和部分结果；通用编辑器不自动证明图与原文机制等价。
