# Experimental apparatus / technical-route Skill

这是原有 `experimental-apparatus-roadmap` 的迭代，继续执行公开题目的 `apparatus_and_technical_route` 工作单，不是另建通用关系图框架。语义模型仍为 `experimental-apparatus-route/v1`；没有固定案例答案、预置判分、真实设备操作参数或 PPT 产物。

将实际工作单、方法、部件清单、图稿、源图和数据文件映射为可编辑分层 SVG、真实 PDF/PNG 及可追溯模型。模型与 SVG 相互绑定，编辑、导出、观察、结果契约均指向当前文件，而非声称“已检查”的孤立 JSON。

## 本次迭代可执行能力

- **工程实体与连接**：部件、独立端口、步骤编号、介质、物质/控制流向、分支、回流、阶段/区域和组件包含。`precedes` 不伪装成物理管线。
- **证据绑定**：实际文件 SHA-256、PDF 物理页或文本行、抽取哈希，以及扫描页/原生位图的 Agent 观察绑定；引用存在不自动证明科学含义。
- **真实数据图**：从显式选定的 CSV 行和列生成可回读的 line/bar/scatter 数据元，保留原始数值、分组、量纲、误差语义和源行号；不做隐式拟合或零填充。
- **生物机制接口**：通用蛋白/基因/其他实体、区室、膜定位、结合线、激活箭头、抑制端点与分组，适配实际任务明确要求的源图和标签。
- **源保留编辑**：标签、节点填充、字号和关系类型颜色；保持未触及对象同步。编辑不能绕过固定框、字体和几何限制。
- **当前文件闭环**：规范化模型哈希、SVG 哈希、JSON 数据元、真实 300-dpi PNG、PDF、编辑/验证/导出报告和强类型结果契约。陈旧伴生文件、未观察或带未决问题的结果保持 `partial`。

## 从真实工作单开始

1. 读 `/input/case.json`、`task.md` 和实际引用的图稿/原始材料；不得从示例复制 `case_id`、引文或科学结论。
2. 用 `init_result.py` 立即建立原契约所有键。缺字段、内容不明或中途失败时保留真实类型和原因。
3. 用 `source_index.py` 索引经 Agent 选定的科学材料，必要时用 `source_preview.py` 和实际图像工具检查源图，之后写 Agent 原始观察并由 `source_review.py` 绑定。
4. 以实体/端口/步骤/关系/区域及可选数据集建模。用 `model_check.py` 验证源、模型、语义和数据。
5. 使用 `make_schematic.py → verify_svg.py → edit_svg.py → model_check.py/verify_svg.py`，复查当前模型及 SVG。
6. 使用带当前模型、索引和验证的 `export_svg.py`，实际查看导出 PNG 及 PDF 的渲染页。
7. 亲自记录观察；用 `review_figure.py → finalize_result.py → check_result.py` 完成闭环。自动检查不代替科学判断。

完整命令及字段要求见 [SKILL.md](SKILL.md)、[模型说明](references/model-schema.md) 和 [输出契约](references/output-contract.md)。

## 环境与依赖

- Python 3.10+，官方 Python 3.12 可用；字体测量依赖 Pillow、fontTools 和 `fc-match`。
- PDF 抽取/预览检查依赖 Poppler 的 `pdftotext`、`pdfinfo`、`pdftoppm`、`pdffonts`。
- 优先可用时使用 CairoSVG；已测试的替代路径是 LibreOffice→PDF→Poppler PNG。
- 仅用标准库并不能完成实测字形、字体变体、CJK 回退和 SVG 导出；不要跳过依赖检查。依赖应按实际环境检查结果和任务授权安装。

先运行 `python scripts/source_index.py --check-env`，不要重跑已知无效的全环境假设。环境已满足 Python 模块时无需重装；需要安装且获任务授权时，使用隔离环境并在该环境中执行后续命令：

```bash
python -m venv /app/work/venv
. /app/work/venv/bin/activate
python -m pip install -r /skills/weekly-skill/requirements.txt
```

从本地 Skill 根执行时，将最后一行的路径替换为本目录的 `requirements.txt`。Poppler、LibreOffice、Fontconfig 为已提供或另行具备的系统命令，不能由该 Python 依赖文件代替。版本与可选后端见 `requirements.txt`。约束不包括任意复杂 CAD、多维立体结构、任意外部 CAD 曲线、安全/运行可行性自动判断。

## 合成示例与回归

`examples/minimal/` 是虚构的供料—泵—反应器—废液—回流/控制接口，另含四行明确标注为合成的 CSV 数据。`examples/biological-interface/` 是虚构区室、膜定位和激活/抑制/结合符号接口。它们不冒充 `figure03` 或真实论文结果。

```bash
python scripts/self_test.py -v
```

九项测试包括真实 PNG/PDF、错误/变更源哈希、步骤/方向/端口、篡改路径、无关设备穿越、固定框字号拒绝、源保留编辑、类型级颜色同步、CSV 回读和生物区域。另一个 `biological-interface` 示例用于验证膜跨越及反馈线不遮蔽节点文字。临时运行结果自动清理；需要能直接交付的 result 时还必须进行该次的实际图面观察，不能由测试脚本预填。

## 主要脚本

- `source_index.py`、`source_preview.py`、`source_review.py`：来源读取与源图观察绑定。
- `chart_data.py`、`chart_svg.py`：CSV 数据解析、误差语义和可回读图表。
- `make_schematic.py`、`text_layout.py`、`verify_svg.py`：布局、字体边界、几何/数据回读。
- `edit_svg.py`：受保护局部编辑及关系类型级配色。
- `export_svg.py`：真实 PDF/PNG、当前哈希和缓存绑定。
- `review_figure.py`：已有 Agent 观察的技术绑定，不实际看图。
- `init_result.py`、`fail_result.py`、`finalize_result.py`、`check_result.py`、`output_contract.py`：字段及类型保留、失败与完成门禁。

## 开源位置

本作品以完整 Skill 目录为仓库根，发布在独立公开仓库：

[github.com/bohrium-manager/experimental-apparatus-roadmap](https://github.com/bohrium-manager/experimental-apparatus-roadmap)

它基于原共享项目的 `experimental-apparatus-roadmap` 目录迭代，保留原模型身份；未修改共享仓库根文件或其他项目。许可证见 [LICENSE](LICENSE)，保留仓库维护者和原贡献者署名。

公开后仍须验证匿名访问及本地发布清单完全一致；本地回归、导出和合成输出都不等于平台成绩。
