# `experimental-apparatus-route/v1` 模型

这是部件—变量—关系—证据的中间表示，不是科学内容自动推断程序。沿用原模型的身份、实体、端口、步骤、关系和区域能力，并扩展了有实际数据的图表及显式生物区域接口。完整可执行实例见 `examples/minimal/model.json`，生物接口见 `examples/biological-interface/model.json`。

## 顶层与稳定标识

必需顶层字段：

```json
{
  "schema_version": "experimental-apparatus-route/v1",
  "case_id": "当前case中的原ID",
  "title": "有来源的图题",
  "sources": [],
  "entities": [],
  "relations": []
}
```

按需添加 `regions`、`localizations`、`groups`、`datasets`、`charts`、`layout`、`uncertainty`、`legend_title` 和说明性 `notes`。`case_id` 不得从公开示例复制到正式任务。实体、关系、分组及其他可见对象 ID 使用稳定 ASCII 标识，跨类型不能重复。相同 label 不是合并设备的依据。

## 来源、版本和证据

```json
{"id":"S1","path":"paper.pdf","sha256":"已实际读取文件的64位SHA-256","version":null}
{"source":"S1","locator":"paper.pdf#page=4","quote":"支持该对象的原文片段"}
```

文本行使用 `#line=N-M`，允许多条证据。引文按空白归一化后必须在所选实际页或行范围内；扫描图或位图可绑定同一物理页/图像的实际 Agent 观察，见 `source_preview.py` 与 `source_review.py`。

`source_index` 绑定以下不同层级的信息，不能互相替代：

- 源文件 `sha256` 与当前文件哈希；
- PDF 抽取器、物理页/行索引，以及 `content_extraction_sha256`；
- 源图预览文件、渲染命令、图像哈希和 Agent 原始观察哈希；
- Agent 对可见标签/符号的逐字观察，以及未决 `issues`。

空白文本页保留物理页号。未识别版本的 `version` 为 `null`。索引或源文件变化时必须重新读取、重建相关证据和图面，不能只手改摘要。引文吻合不证明科学蕴含；由 Agent 对照当前任务的图稿和上下文判断映射是否完整。

## 实体、数量与步骤

`entities[]` 最少应有稳定 `id`、有依据的 `label`、明确的 `kind` 和 `evidence`。工程类可用 `tank`、`pump`、`reactor`、`valve`、`heat_exchanger`、`column`、`chamber`、`sensor`、`controller`、`instrument`、`separator`、`feed`、`waste`、`process_step`、`milestone`、`decision` 或材料明确要求、`other` 明确限定的类型。扩展生物类包括 `gene`、`protein`、`complex`、`small_molecule`、`metabolite`、`transcript`、`transcript_consequence`、`other`。

`step` 是来源支持的正整数，逐个显示为 `Step N`。重复步骤拒绝；步骤有间隔时保留原编号，不按图面位置重排。生物状态不能用“第几步”代替不同状态；需要区分时建立独立实体 ID。

设备可用 `color` 或受支持的 `style.fill/stroke/font_size` 局部样式。型号、数量、物理工作条件和符号类型均须从材料核实。无关颜色不得冒充温度、压力或统计编码。

## 端口与有效方向

```json
{"id":"out","label":"out","side":"east","offset":0.35,"direction":"out","evidence":[]}
```

- 设备内端口 ID 唯一；连接引用的端口必须已声明且具备证据。
- `side` 为 `north/south/east/west`，`0<offset<1`。这是绘图几何布局，除非原文明确说明，不代表现实安装方向。
- `direction` 使用 `in/out/bidirectional/signal/unknown`。无法判明时不能靠一条确定管线掩盖。
- 端口圈、文字和边的端点均带 SVG 证据属性；端口文字放入节点正文，不是重复绘制的一串接口 ID。

## 关系、反向语义与绕行

```json
{
  "id":"F1","source":"FT1","target":"P1",
  "type":"transports","direction":"forward",
  "source_port":"out","target_port":"in",
  "medium":"liquid","label":"liquid feed","evidence":[]
}
```

支持 `transports`、`controls`、`precedes`、`activates`、`inhibits`、`binds`、`modifies`、`indirect`、`associated`。图例显示本图实际使用的类型，颜色/线型/箭头来自同一类型规则。

- `transports` 和 `controls` 要求显式 `source_port/target_port/medium`，不能假设能接入。
- `direction` 支持 `forward/reverse/bidirectional/undirected/unknown`。`reverse` 以交换后的有效源/目标进行布局和标记，端口名称必须与有效端点归属一致；不能只翻转箭头不变化几何。
- `precedes` 适合纯技术步骤，不要求、也不应推断物质端口。`binds` 一般为无向结合线；`activates/inhibits` 分别对应箭头/抑制端点，不能混用。
- 分流、合流、反馈须逐条建有依据的关系。`route=outer_left/outer_right` 选择排版绕行通道，不是新增实验管路或运行条件。
- 当前自动路由保持所选端口端点和短引出段。纵向跨层的相向端口使用避开实际节点框的外侧折线；曲线路由仍必须实际看图。

## 区域、组件与生物接口

`regions[]` 提供 `id/label/kind/order/evidence`，`kind` 为 `stage/zone/compartment/membrane`。`localizations[]` 通过 `entity/region/placement/evidence` 指定归属；普通区域用 `inside`，膜区用 `membrane`。区域顺序是此图的材料/布局顺序，不是虚构的普适细胞拓扑。

同一 SVG 实体只能放在一个区域。源材料区分不同修饰态、结合态或转移状态时，使用不同 ID 并保持各自证据。`groups[]` 用于来源支持的组件包含，组内成员必须存在；非成员不能被装饰性圈选包围。

显性生物样式包括：基因标签斜体、膜区双线和跨越膜区节点、结合线、激活箭头、抑制端点及反馈曲线分离。通用生物示例不代表任意生物通路自动成立；对源图中的复杂器官、立体结构或>当前模型类型，应明确标注限制并实际检查。

## 真实 CSV 数据集与图表

核心字段取自公开合成接口示例：

```json
{
  "datasets": [
    {
      "id":"DEMO_DATA",
      "source":"S2",
      "columns":{"label":"phase","x":"time_h","y":"rate","error_plus":"sd","error_minus":"sd"},
      "select_rows":[2,3,4,5]
    }
  ],
  "charts": [
    {
      "id":"DEMO_CHART","kind":"line","dataset":"DEMO_DATA",
      "title":"合成接口数据图（非实验结果）",
      "x_label":"时间","y_label":"示例速率",
      "x_unit":"h","y_unit":"synthetic-unit",
      "error_kind":"sd","series_by":"phase",
      "width":650,"height":320,
      "evidence":[]
    }
  ]
}
```

执行时该示例图表/数据集还需要真实引文，不能用这里的空 `evidence` 代替。数据集也应引用支持其选择行、分组及误差定义的材料。

- 当前结构化数据输入是 UTF-8 CSV，表头在第 1 行。`columns.*` 和 `series_by` 都必须是实际存在的列名；使用非空、明确的物理行号 `select_rows`，不能默认抹除某些观测。
- `kind` 支持 `line/bar/scatter`。折线连接所选观测，不是回归拟合。条形或散点的轴线含义、量纲和分组必须真实对应数据；不把类别索引伪装为物理连续量。
- 保存原数值字符串、解析数、源行/列、源 ID、源路径与文件哈希的独立身份。SVG 像素坐标不是原始测量值，也不能据此重构毫不存在的数据。
- 没有 CSV 或字段/单位不明时，不创建曲线。缺值、非数值和 NaN/Inf 不填 0；未知错误类型、轴选项或缺语义直接拒绝或成为完成阻断项。
- `series_by` 值为空表示不分组；分组名来自真实字段内容。刻度由所选值的有限范围生成，不把最后数据位置偷偷改成整十刻度。

### 误差语义

`error_kind` 不可含混：

| 值 | 正确解释 |
|---|---|
| `none` | 未声明误差列；不能在提供误差映射时静默忽略 |
| `sd` / `sem` / `ci95` | 原字段按材料给出的非负误差幅值分别解释，不互相推导 |
| `range` | 按材料给出的正负幅值范围；与绝对上下界区分 |
| `absolute_interval` | `error_plus/error_minus` 映射实际观测上界/下界，保留其原始值并计算相对中心的作图幅值 |
| `unspecified` | 仅有来源不明的误差字段；保留并作为完成阻断，不自动标成 SD |

SD、SEM、CI95 及范围幅值不能为负。绝对区间的原始上下界本身可以为负，不能因此误判非法。图例与 `data-error-*` 记录使用同一种语义；SVG 读回保存原始值和必要的派生误差幅值，兼容负物理下界。

## 字体、布局和局部编辑边界

`layout.node_gap` 与 `layout.rank_gap` 是像素间距，可按本图密度调整；不能将布局变化解释为实验改变。初始布局用实际字形、字体变体和完整源字符进行行宽/行高计算；不使用按行数任意截断、插入无来源空格或删换中文片段。

`set_font_size` 仅允许 8–64 px 范围的有限数值。局部标签/字号能否原地修改，取决于当前固定节点内实际字形、步骤和端口正文是否仍能容纳；不足时要求模型重排，而不是硬塞进框。

独立回读支持的自动几何是当前明确的绝对 `M/L/C` 路径和本模型生成的形状。随意外部 CAD 路径、立体器件和复杂自由曲线不在全面自动验证范围内。技术元数据、字体覆盖和模型哈希均不等于最终可读性或科学正确性证明。
