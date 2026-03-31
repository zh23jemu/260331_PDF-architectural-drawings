import pymupdf
import json
import re
import sys
from shapely.geometry import box as shp_box
from shapely.ops import unary_union

# ── 读取数据 ──────────────────────────────────────────
if len(sys.argv) < 2:
    print("用法：python render_corridor.py <project_name>")
    sys.exit(1)

project_name = sys.argv[1]
with open(f"data/projects/{project_name}/sous_data.json", encoding='utf-8') as f:
    data = json.load(f)

sous           = data['sous']
pairs          = data['pairs']
excluded_areas = data.get('excluded_areas', [])
excluded_fill  = data.get('excluded_fill', [])
PDF_PATH       = data['pdf_path']

# ══════════════════════════════════════════════════════
# Step 1: 自动识别比例尺
# ══════════════════════════════════════════════════════
doc   = pymupdf.open(PDF_PATH)
page  = doc[0]
words = page.get_text('words')

SCALE_PATTERN = re.compile(r'1\s*[:\：]\s*(50|100|150|200|250|500)', re.IGNORECASE)
found_scales  = list(dict.fromkeys(
    int(m.group(1))
    for w in words
    for m in [SCALE_PATTERN.search(w[4])] if m
))

print("=" * 50)
print("【比例尺识别】")
if found_scales:
    print(f"  图纸中找到：{['1:'+str(s) for s in found_scales]}")
    suggested = found_scales[0]
else:
    print("  未找到比例尺标注")
    suggested = 100

user_input = input(f"\n请确认比例尺分母（直接回车使用 {suggested}）：").strip()
scale = int(user_input) if user_input.isdigit() else suggested
print(f"  使用比例尺 1:{scale}")

# ══════════════════════════════════════════════════════
# Step 2: 计算两层 buffer 距离
# ══════════════════════════════════════════════════════
MM_TO_PT = 72 / 25.4

def mm_to_pt(mm):
    return mm * (1 / scale) * MM_TO_PT

MIN_CORRIDOR_MM = 1000
MAX_CORRIDOR_MM = 8000
WALL_OFFSET_PT  = 4   # 线往外偏移的距离（pt），按需调整

min_buf = mm_to_pt(MIN_CORRIDOR_MM)
max_buf = mm_to_pt(MAX_CORRIDOR_MM)

print(f"\n【Buffer 距离】")
print(f"  走廊最小宽 {MIN_CORRIDOR_MM}mm -> {min_buf:.1f}pt")
print(f"  走廊最大宽 {MAX_CORRIDOR_MM}mm -> {max_buf:.1f}pt")

confirm = input(f"\n直接回车确认，或输入 min,max 覆盖（如 45,85）：").strip()
if confirm:
    try:
        parts   = confirm.split(',')
        min_buf = float(parts[0])
        max_buf = float(parts[1])
    except Exception:
        print("  输入格式有误，使用默认值")
print(f"  使用 {min_buf:.1f}pt / {max_buf:.1f}pt")

# ══════════════════════════════════════════════════════
# Step 3: 识别 corridor wall
# 每个SOU每条边单独判断，两条边各画一条粉线
# ══════════════════════════════════════════════════════
sou_polys  = [shp_box(s['x0'], s['y0'], s['x1'], s['y1']) for s in sous]
excl_polys = [shp_box(e['x0'], e['y0'], e['x1'], e['y1'])
              for e in data.get('excluded_areas', [])]
excl_union = unary_union(excl_polys) if excl_polys else None

corridor_walls = []

for i, sou in enumerate(sous):
    x0, y0, x1, y1 = sou['x0'], sou['y0'], sou['x1'], sou['y1']

    sides = {
        'top':    {
            'probe_min': shp_box(x0, y0 - min_buf, x1, y0),
            'probe_max': shp_box(x0, y0 - max_buf, x1, y0),
            'line': [x0, y0 - WALL_OFFSET_PT, x1, y0 - WALL_OFFSET_PT],
        },
        'bottom': {
            'probe_min': shp_box(x0, y1, x1, y1 + min_buf),
            'probe_max': shp_box(x0, y1, x1, y1 + max_buf),
            'line': [x0, y1 + WALL_OFFSET_PT, x1, y1 + WALL_OFFSET_PT],
        },
        'left':   {
            'probe_min': shp_box(x0 - min_buf, y0, x0, y1),
            'probe_max': shp_box(x0 - max_buf, y0, x0, y1),
            'line': [x0 - WALL_OFFSET_PT, y0, x0 - WALL_OFFSET_PT, y1],
        },
        'right':  {
            'probe_min': shp_box(x1, y0, x1 + min_buf, y1),
            'probe_max': shp_box(x1, y0, x1 + max_buf, y1),
            'line': [x1 + WALL_OFFSET_PT, y0, x1 + WALL_OFFSET_PT, y1],
        },
    }

    for side_name, s in sides.items():

        # 条件1：第一层内不能有其他 SOU（太近 = ITW 方向）
        too_close = any(
            j != i and s['probe_min'].intersects(sou_polys[j])
            for j in range(len(sous))
        )
        if too_close:
            continue

        # 条件2（已移除）

        # 条件3：第二层内必须有其他 SOU（否则是外墙）
        has_neighbor = any(
            j != i and s['probe_max'].intersects(sou_polys[j])
            for j in range(len(sous))
        )
        if not has_neighbor:
            continue

        corridor_walls.append({
            'sou':  sou['name'],
            'side': side_name,
            'line': s['line'],
        })

print(f"\n【Corridor Wall】找到 {len(corridor_walls)} 条")
for cw in corridor_walls:
    ln = cw['line']
    print(f"  {cw['sou']:20} {cw['side']:8} "
          f"({round(ln[0])},{round(ln[1])}) -> ({round(ln[2])},{round(ln[3])})")

# ══════════════════════════════════════════════════════
# Step 4: 画粉色线到 PDF
# ══════════════════════════════════════════════════════

def clip_line(line, excluded_areas):
    """
    把线段中被排除区域覆盖的部分裁掉，返回剩余线段列表。
    line = [x0, y0, x1, y1]
    水平线：y0==y1，按x方向裁剪
    垂直线：x0==x1，按y方向裁剪
    """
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


out_pdf = f"data/projects/{project_name}/output/output_annotated.pdf"
tmp_pdf = f"data/projects/{project_name}/output/output_annotated_tmp.pdf"

try:
    doc2 = pymupdf.open(out_pdf)
except Exception:
    doc2 = pymupdf.open(PDF_PATH)

page2 = doc2[0]

drawn = 0
for cw in corridor_walls:
    clipped = clip_line(cw['line'], excluded_fill)
    for ln in clipped:
        annot = page2.add_line_annot(
            p1=pymupdf.Point(ln[0], ln[1]),
            p2=pymupdf.Point(ln[2], ln[3])
        )
        annot.set_colors(stroke=(0.863, 0.039, 0.706))
        annot.set_border(width=6)
        annot.set_opacity(0.5)
        annot.update()
        drawn += 1

import shutil
doc2.save(tmp_pdf, deflate=True)
doc2.close()
shutil.move(tmp_pdf, out_pdf)
print(f"\n已保存：{out_pdf}  ({drawn} 条线段，粉色)")
