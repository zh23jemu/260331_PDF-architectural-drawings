import pymupdf
import json
import sys
from collections import defaultdict

# ── 读取数据 ──────────────────────────────────────────
if len(sys.argv) < 2:
    print("用法：python render_itw.py <project_name>")
    sys.exit(1)

project_name = sys.argv[1]
with open(f"data/projects/{project_name}/sous_data.json", encoding='utf-8') as f:
    data = json.load(f)

sous         = data['sous']
pairs        = data['pairs']
excluded_fill = data.get('excluded_areas', [])


def merge_segments(segs, axis):
    """
    把同一条线上的多段线段合并成一条。
    axis='y'：水平线段，按y值分组，合并x范围
    axis='x'：垂直线段，按x值分组，合并y范围
    """
    groups = defaultdict(list)
    if axis == 'y':
        for s in segs:
            groups[round(s[1])].append(s)
        return [
            [min(s[0] for s in g), g[0][1], max(s[2] for s in g), g[0][1]]
            for g in groups.values()
        ]
    else:
        for s in segs:
            groups[round(s[0])].append(s)
        return [
            [g[0][0], min(s[1] for s in g), g[0][0], max(s[3] for s in g)]
            for g in groups.values()
        ]


def get_wall_line(sou_a, sou_b):
    """
    找两个相邻SOU之间实际面对面的墙线：
    - 上下关系：A的y最大水平线段 vs B的y最小水平线段，取较短的
    - 左右关系：A的x最大垂直线段 vs B的x最小垂直线段，取较短的
    """
    cx_a = (sou_a['x0'] + sou_a['x1']) / 2
    cy_a = (sou_a['y0'] + sou_a['y1']) / 2
    cx_b = (sou_b['x0'] + sou_b['x1']) / 2
    cy_b = (sou_b['y0'] + sou_b['y1']) / 2

    if abs(cy_a - cy_b) > abs(cx_a - cx_b):
        # 上下关系
        h_a = merge_segments(sou_a.get('h_segs', []), 'y')
        h_b = merge_segments(sou_b.get('h_segs', []), 'y')
        if not h_a or not h_b:
            return None
        if cy_a < cy_b:
            edge_a = max(h_a, key=lambda s: s[1])  # A的最下边
            edge_b = min(h_b, key=lambda s: s[1])  # B的最上边
        else:
            edge_a = min(h_a, key=lambda s: s[1])  # A的最上边
            edge_b = max(h_b, key=lambda s: s[1])  # B的最下边
        mid_y = (edge_a[1] + edge_b[1]) / 2
        x0 = max(edge_a[0], edge_b[0])
        x1 = min(edge_a[2], edge_b[2])
        if x1 <= x0:
            return None
        return [x0, mid_y, x1, mid_y]
    else:
        # 左右关系
        v_a = merge_segments(sou_a.get('v_segs', []), 'x')
        v_b = merge_segments(sou_b.get('v_segs', []), 'x')
        if not v_a or not v_b:
            return None
        if cx_a < cx_b:
            edge_a = max(v_a, key=lambda s: s[0])  # A的最右边
            edge_b = min(v_b, key=lambda s: s[0])  # B的最左边
        else:
            edge_a = min(v_a, key=lambda s: s[0])  # A的最左边
            edge_b = max(v_b, key=lambda s: s[0])  # B的最右边
        mid_x = (edge_a[0] + edge_b[0]) / 2
        y0 = max(edge_a[1], edge_b[1])
        y1 = min(edge_a[3], edge_b[3])
        if y1 <= y0:
            return None
        return [mid_x, y0, mid_x, y1]


def clip_line(line, excluded_areas):
    x0, y0, x1, y1 = line
    is_horizontal = abs(y0 - y1) < 1
    if is_horizontal:
        segments = [(x0, x1)]
        for e in excluded_areas:
            if not (e['y0'] - 5 <= y0 <= e['y1'] + 5):
                continue
            new_segments = []
            for seg_x0, seg_x1 in segments:
                if e['x1'] <= seg_x0 or e['x0'] >= seg_x1:
                    new_segments.append((seg_x0, seg_x1))
                else:
                    if seg_x0 < e['x0']:
                        new_segments.append((seg_x0, e['x0']))
                    if e['x1'] < seg_x1:
                        new_segments.append((e['x1'], seg_x1))
            segments = new_segments
        return [[sx0, y0, sx1, y1] for sx0, sx1 in segments if sx1 - sx0 > 5]
    else:
        segments = [(y0, y1)]
        for e in excluded_areas:
            if not (e['x0'] - 5 <= x0 <= e['x1'] + 5):
                continue
            new_segments = []
            for seg_y0, seg_y1 in segments:
                if e['y1'] <= seg_y0 or e['y0'] >= seg_y1:
                    new_segments.append((seg_y0, seg_y1))
                else:
                    if seg_y0 < e['y0']:
                        new_segments.append((seg_y0, e['y0']))
                    if e['y1'] < seg_y1:
                        new_segments.append((e['y1'], seg_y1))
            segments = new_segments
        return [[x0, sy0, x1, sy1] for sy0, sy1 in segments if sy1 - sy0 > 5]


# ── 在原始PDF上叠加橙线（Line annotation，Bluebeam可编辑）──
out_pdf = f"data/projects/{project_name}/output/output_annotated.pdf"
doc  = pymupdf.open(data['pdf_path'])
page = doc[0]

drawn = 0
for p in pairs:
    a    = sous[p['i']]
    b    = sous[p['j']]
    line = get_wall_line(a, b)
    if line:
        clipped = clip_line(line, excluded_fill)
        for ln in clipped:
            annot = page.add_line_annot(
                p1=pymupdf.Point(ln[0], ln[1]),
                p2=pymupdf.Point(ln[2], ln[3])
            )
            annot.set_colors(stroke=(1, 0.639, 0))  # 橙色
            annot.set_border(width=6)
            annot.set_opacity(0.5)
            annot.update()
            drawn += 1
    else:
        print(f"  {a['name']} <-> {b['name']}: 警告 找不到边")

doc.save(out_pdf, deflate=True)
print(f"\n已保存：{out_pdf}  ({drawn} 条 ITW)")
