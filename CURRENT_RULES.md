# 当前算法说明

本文档描述 [wall_detector.py](/C:/Coding/260331_PDF-architectural-drawings/wall_detector.py) 里当前实际生效的算法，也就是运行：

```powershell
.\.venv\Scripts\python.exe .\wall_detector.py --input .\1.pdf --output-pdf .\annotated_walls.pdf --output-json .\walls.json
```

时真正走到的逻辑。

结论先写在前面：

- 当前主流程只依赖原始矢量 PDF [1.pdf](/C:/Coding/260331_PDF-architectural-drawings/1.pdf)
- 主入口是 `detect_walls()`
- 当前输出只包含两类结果：`corridor` 和 `itw`
- 文件里仍然保留了一些旧函数，例如 seed / 二次语义分类相关函数，但它们不在当前主流程里

## 1. 当前主流程

`detect_walls(page)` 当前顺序是：

1. 提取文字 token：公共空间、阳台
2. 从填充图元里恢复住户区域 `sous`
3. 从原始矢量线里抽取墙体候选 `candidates`
4. 基于住户边界生成 `corridor`
5. 给 `corridor` 分配绘制边并拼接同列竖线
6. 基于住户邻接关系生成 `itw`
7. 对横向 `itw` 做阳台裁切
8. 对右侧阳台相邻 `itw` 做必要边界延伸
9. 过滤、去重后输出

对应代码入口在 [wall_detector.py](/C:/Coding/260331_PDF-architectural-drawings/wall_detector.py#L816)。

## 2. 原始墙体候选提取

墙体候选完全来自原始 PDF 里的矢量几何：

- 读取 `l` 线段
- 读取 `re` 矩形边
- 只保留接近水平或垂直的几何

关键阈值：

- `AXIS_TOL = 0.6`
- `MERGE_GAP = 3.0`
- `PAIR_MIN_THICKNESS = 2.5`
- `PAIR_MAX_THICKNESS = 8.0`
- `PAIR_MIN_OVERLAP = 24.0`
- `MIN_COMPONENT_AREA = 800.0`

处理步骤：

1. `extract_segments()` 提取水平/竖向线段
2. `merge_collinear()` 合并共线碎段
3. `paired_strips()` 用两条平行线配对成墙带
4. `merge_parallel_strips()` 合并同轨相邻墙带
5. `filter_to_major_components()` 去掉面积过小的孤立组件

这一步产物是 `WallStrip` 候选墙带，方向只会是 `vertical` 或 `horizontal`。

## 3. 文字与比例尺

代码会读取三类文字：

- 户号：`L.xx.xx`
- 公共空间：`CIRCULATION`、`CORRIDOR`、`COMMUNAL`、`LOBBY`、`LIFT`、`STAIR`、`STAIRS`、`CORE`
- 阳台：`BALCONY`、`BALCONIES`、`BAL`、`BALC`、`TERRACE`

另外会从图纸里读取比例尺：

- 正则：`1:50 / 1:100 / 1:150 / 1:200 / 1:250 / 1:500`
- 默认比例尺分母是 `100`

`corridor` 的缓冲距离不是固定 pt，而是按图纸比例换算：

- 近缓冲：`MIN_CORRIDOR_MM = 1000 mm`
- 远缓冲：`MAX_CORRIDOR_MM = 8000 mm`

也就是当前实际逻辑是“毫米阈值 + 比例尺换算”，不是写死某个 pt 值。

## 4. 住户区域识别

住户区域 `sous` 是从 PDF 的填充图元里恢复出来的，不是从参考标注 PDF 倒推。

规则如下：

1. 只看有填充色、且不是纯白/纯黑的 drawing
2. 过滤太小的填充块
3. 过滤长宽比过于极端的填充块，阈值 `MAX_FILLED_RATIO = 4.0`
4. 如果填充块里只有排除关键词，没有户号，则记为排除区
5. 对每个户号文字，找包住它的填充块，建立一个 `sou`
6. 同时提取该填充块的水平/竖向轮廓段 `h_segs` / `v_segs`
7. 再把额外的排除关键词文字扩成排除框，避免把楼梯、电梯、阳台等识别成住户

当前排除关键词包括：

- `BAL`
- `BALC`
- `BALCONY`
- `BALCONIES`
- `BALC.`
- `TERRACE`
- `STAIR`
- `STAIRS`
- `STAIRCASE`
- `LIFT`
- `VOID`
- `COMMS`
- `COMM`
- `PLANTER`
- `BIN`
- `BUGGY`
- `DRYING`
- `STORAGE`
- `BREAKOUT`
- `RISER`

## 5. `corridor` 生成规则

`corridor` 当前完全由 `build_corridor_from_units()` 生成，不走旧的 `classify_strip()`。

### 5.1 基础判定

对每个住户区域的四条边分别建两个缓冲带：

- `probe_min`：近缓冲
- `probe_max`：远缓冲

判定规则：

- 如果近缓冲里已经碰到别的住户，这一侧不是 `corridor`
- 如果近缓冲没有住户，但远缓冲里能碰到别的住户，这一侧是 `corridor`

生成的是住户边外偏 `WALL_OFFSET_PT = 4.0` pt 的线。

### 5.2 竖向列补段

对左/右两侧的竖向 `corridor`，代码会按 `x` 归列，再尝试补缺段。

补段条件：

- 同列同侧已经有已识别 `corridor`
- 当前住户这一侧尚未入选
- 与相邻已识别段的上下缝隙不超过 `8 pt`
- 外侧近缓冲里仍然没有别的住户

补段时还会做两件事：

- 尽量把端点贴齐上下邻段
- 如果原始候选墙带里存在同列竖墙，允许把线段终点延到真实墙带范围

### 5.3 `corridor` 墙带生成

`corridor` 不是直接拿原始候选墙厚来画，而是先由住户边生成一条线，再通过 `strip_from_line()` 扩成约 `5 pt` 厚的窄墙带：

- 竖向：`x ± 2.5`
- 横向：`y ± 2.5`

来源类型写成 `unit_side`，默认置信度 `0.92`。

## 6. `corridor` 粉线绘制规则

`corridor` 最终渲染为单条粉线，不填满整堵墙。

当前颜色与样式：

- `CORRIDOR_COLOR = (0.863, 0.039, 0.706)`
- 线宽 `6 pt`
- 透明度 `0.5`

绘线逻辑分两层：

1. `assign_corridor_render_lines()` 先根据 `render_side` 或最近公共空间文字，给每段 `corridor` 指定绘制边
2. `connect_corridor_vertical_runs()` 再把同列竖向粉线的小断口接上

默认边规则：

- 竖墙按 `left/right`
- 横墙按 `top/bottom`

实际画线时，`corridor_render_line()` 还会把线再往墙外推一点，默认净空约 `4.6 pt`，避免压在墙体中间。

### 6.1 同列断口拼接

对于同列竖向粉线：

- 按 `render_line.x` 分组
- 自上而下排序
- 如果相邻两段间隙 `<= 8 pt`
- 则把后一段起点直接接到前一段终点

当前主流程里启用的是这个“拼接已识别段”的规则。

### 6.2 当前主流程里未启用的旧规则

文件里还保留了两个和粉线列有关的旧函数：

- `align_corridor_columns()`
- `infer_missing_corridor_segments()`

它们当前没有被 `detect_walls()` 调用，所以不属于当前实际生效算法。

## 7. `itw` 生成规则

`itw` 当前完全由 `build_itw_from_units()` 生成。

### 7.1 先找住户邻接对

`build_adjacent_pairs()` 会把两个住户区域距离小于 `ADJACENCY_DIST = 20.0` pt 的配成一对。

### 7.2 再求两户之间的分隔中线

`pair_wall_line()` 根据两户是上下相邻还是左右相邻：

- 上下相邻：取双方相对的水平轮廓边，求中间线
- 左右相邻：取双方相对的竖向轮廓边，求中间线

要求双方面对边有真实重叠，否则不生成。

### 7.3 再回贴真实墙带

`match_itw_candidate()` 会在原始候选墙带里找最匹配的一条：

- 中心线偏差必须 `<= 10 pt`
- 有效重叠必须 `>= 24 pt`
- 评分同时考虑中心偏差和两端长度偏差

如果匹配成功：

- 用真实候选墙带的厚度和范围
- 再按住户中线轻微裁掉过长部分
- 来源类型记为 `unit_pair`
- 置信度 `0.95`

如果匹配失败：

- 直接用住户中线通过 `strip_from_line()` 生成一个薄墙带
- 置信度 `0.88`

## 8. `itw` 阳台修正

当前只对横向 `itw` 做阳台相关后处理。

### 8.1 阳台裁切

`trim_itw_against_balconies()` 规则：

- 找与该横墙在 x 范围接近、且 y 层位距离不超过 `55 pt` 的阳台文字
- 如果阳台在左侧，左端裁到 `label_x + 12`
- 如果阳台在右侧，右端裁到 `label_x - 12`
- 如果是靠近参考右端的右侧阳台，也会优先收回到 `render_line` 的右端

另外还有两个保护条件：

- 裁完后长度小于 `MIN_CLASSIFIED_SPAN = 35.0` 的墙直接丢弃
- 如果裁切后长度不到原长度的 `45%`，且附近确实有阳台，也丢弃

### 8.2 右侧阳台边界延伸

`extend_right_balcony_itw_to_boundary()` 只处理横向 `itw`。

规则：

- 如果墙右侧外面还有阳台文字，且层位距离不超过 `85 pt`
- 从原始 PDF 的竖向结构线里找位于当前右端和阳台之间的最近一条边界线
- 只有当该边界线比当前右端多出 `20 pt` 以上时，才允许把右端延过去

这一步的目标是把右侧阳台入口前应该延到结构边界的横墙补齐，但避免只多出一两 pt 的无意义延长。

## 9. 去重与最小长度

输出前会执行 `dedupe_strips()`：

- 过滤掉 `span < 35 pt` 的结果
- 同类、同方向、同轨中心接近的墙，如果重叠率 `>= 0.7`，只保留一条
- 排序时更偏向保留跨度更长、置信度更高的条目

## 10. 渲染与输出

渲染规则：

- `corridor`：画粉色 line annotation
- `itw`：画黄色半透明矩形

`itw` 当前参数：

- `ITW_COLOR = (1.0, 0.74, 0.24)`
- `ITW_FILL_OPACITY = 0.58`

输出文件：

- PDF: [annotated_walls.pdf](/C:/Coding/260331_PDF-architectural-drawings/annotated_walls.pdf)
- JSON: [walls.json](/C:/Coding/260331_PDF-architectural-drawings/walls.json)

`walls.json` 每条记录包含：

- `class`
- `confidence`
- `source_type`
- `bbox`
- `polygon`
- `side_a_label`
- `side_b_label`
- `render_line`
- `render_side`

## 11. 当前未走主流程的保留代码

下面这些函数仍然存在于 [wall_detector.py](/C:/Coding/260331_PDF-architectural-drawings/wall_detector.py)，但不属于当前 `detect_walls()` 实际执行路径：

- `classify_strip()`
- `side_semantics()`
- `promote_corridor_columns()`
- `load_seed_walls()`
- `trim_right_balcony_itw_to_seed()`
- `align_corridor_columns()`
- `infer_missing_corridor_segments()`

这说明当前版本虽然保留了旧的 seed / 二次语义分类代码，但运行时主路径已经是：

- 原始 PDF 几何
- 住户填充区域
- 邻接关系
- 阳台后处理

而不是参考标注驱动。

## 12. 最简总结

如果只用一句话概括当前算法：

先从原始 PDF 恢复住户区域和墙体候选，再用住户对住户、住户对内部空间的几何关系生成 `itw` 与 `corridor`，最后对粉线连续性和阳台相邻横墙做后处理。
