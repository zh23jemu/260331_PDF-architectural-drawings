import pymupdf
import glob
import re
import json
import sys
from shapely.geometry import box as shp_box

# ══════════════════════════════════════════════════════
# 配置：从 run_config.json 读取
# 用法：python find_sous.py <project_name>
# ══════════════════════════════════════════════════════
if len(sys.argv) < 2:
    print("用法：python find_sous.py <project_name>")
    sys.exit(1)

project_name = sys.argv[1]
config_path = f"data/projects/{project_name}/run_config.json"
with open(config_path, encoding='utf-8') as f:
    config = json.load(f)

ROOM_PATTERN      = config["ROOM_PATTERN"]
INPUT_DIR         = config["input_dir"]
OUTPUT_DIR        = config["output_dir"]
MAX_RATIO         = 4.0
ADJACENCY_DIST    = 20
SEGMENT_TOLERANCE = 2

EXCLUDE_KEYWORDS = [
    'BAL', 'BALC', 'BALCONY', 'BALCONIES', 'BALC.', 'TERRACE',
    'STAIR', 'STAIRS', 'STAIRCASE',
    'LIFT',
    'VOID', 'COMMS', 'COMM', 'PLANTER',
    'BIN', 'BUGGY', 'DRYING', 'STORAGE', 'BREAKOUT',
    'RISER',
]

CIRCULATION_KEYWORDS = ['CIRCULATION', 'CORRIDOR', 'COMMUNAL']
# ══════════════════════════════════════════════════════


def extract_segments(drawing):
    """
    从色块路径点提取所有水平和垂直线段。
    同时处理 'l'（直线）和 're'（矩形）两种格式，
    兼容不同PDF导出方式。
    """
    h_segs = []
    v_segs = []

    for item in drawing.get('items', []):
        if item[0] == 'l':
            x1 = round(item[1].x, SEGMENT_TOLERANCE)
            y1 = round(item[1].y, SEGMENT_TOLERANCE)
            x2 = round(item[2].x, SEGMENT_TOLERANCE)
            y2 = round(item[2].y, SEGMENT_TOLERANCE)
            if abs(y1-y2) < 1 and abs(x1-x2) > 5:
                h_segs.append([min(x1,x2), (y1+y2)/2, max(x1,x2), (y1+y2)/2])
            elif abs(x1-x2) < 1 and abs(y1-y2) > 5:
                v_segs.append([(x1+x2)/2, min(y1,y2), (x1+x2)/2, max(y1,y2)])

        elif item[0] == 're':
            r = item[1]
            rx0 = round(r.x0, SEGMENT_TOLERANCE)
            ry0 = round(r.y0, SEGMENT_TOLERANCE)
            rx1 = round(r.x1, SEGMENT_TOLERANCE)
            ry1 = round(r.y1, SEGMENT_TOLERANCE)
            if rx1-rx0 > 5:
                h_segs.append([rx0, ry0, rx1, ry0])  # 上边
                h_segs.append([rx0, ry1, rx1, ry1])  # 下边
            if ry1-ry0 > 5:
                v_segs.append([rx0, ry0, rx0, ry1])  # 左边
                v_segs.append([rx1, ry0, rx1, ry1])  # 右边

    return h_segs, v_segs


# ── 加载文件 ─────────────────────────────────────────
path = [p for p in glob.glob(f"{INPUT_DIR}*.pdf") if "output_annotated" not in p][0]
print(f"读取：{path}")
doc = pymupdf.open(path)
page = doc[0]
drawings = page.get_drawings()
words = page.get_text('words')

# ── 识别 filled 区域和 excluded_areas（方法1：靠填充色+关键词）──
filled = []
excluded_areas = []  # list of dict {x0,y0,x1,y1}

for d in drawings:
    if not d.get('fill') or d['fill'] in [(1,1,1), (0,0,0)]:
        continue
    r = d['rect']
    if r.width < 30 or r.height < 30:
        continue
    if r.width/max(r.height,1) >= MAX_RATIO or r.height/max(r.width,1) >= MAX_RATIO:
        continue
    area_words = page.get_text('words', clip=r)
    has_exclude = any(w[4] in EXCLUDE_KEYWORDS for w in area_words)
    has_room    = any(re.search(ROOM_PATTERN, w[4]) for w in area_words)
    if has_exclude and not has_room:
        excluded_areas.append({'x0': r.x0, 'y0': r.y0, 'x1': r.x1, 'y1': r.y1})
    elif r.width >= 50 and r.height >= 50:
        filled.append(d)

print(f"填充色排除区域：{len(excluded_areas)} 个")

# ── 识别 SOU ─────────────────────────────────────────
room_words = [w for w in words if re.search(ROOM_PATTERN, w[4])]

sous = []
for rw in room_words:
    rx = (rw[0]+rw[2])/2
    ry = (rw[1]+rw[3])/2
    for d in filled:
        r = d['rect']
        if not (r.x0 <= rx <= r.x1 and r.y0 <= ry <= r.y1):
            continue
        already = any(abs(s['x0']-r.x0)<5 and abs(s['y0']-r.y0)<5 for s in sous)
        if already:
            break
        is_excluded = any(
            abs(e['x0']-r.x0)<5 and abs(e['y0']-r.y0)<5
            for e in excluded_areas
        )
        if is_excluded:
            break
        h_segs, v_segs = extract_segments(d)
        sous.append({
            'name':   rw[4],
            'x0': r.x0, 'y0': r.y0, 'x1': r.x1, 'y1': r.y1,
            'h_segs': h_segs,
            'v_segs': v_segs,
        })
        break

# ── 排除区域补充（方法2：靠关键词文字位置）────────────
# 适用于 balcony/stairs 没有填充色的图纸
# 找所有排除关键词文字，如果不在任何SOU内，用文字bbox建排除区域
sou_polys = [
    shp_box(s['x0'], s['y0'], s['x1'], s['y1']) for s in sous
]

text_excluded_count = 0
for w in words:
    if w[4] not in EXCLUDE_KEYWORDS:
        continue
    wx0, wy0, wx1, wy1 = w[0], w[1], w[2], w[3]
    wcx, wcy = (wx0+wx1)/2, (wy0+wy1)/2
    # 如果这个关键词在某个SOU内部，跳过（SOU里也可能含 BAL 文字）
    in_sou = any(
        s['x0'] <= wcx <= s['x1'] and s['y0'] <= wcy <= s['y1']
        for s in sous
    )
    if in_sou:
        continue
    # 检查是否已经被填充色方法覆盖
    already_excluded = any(
        e['x0'] <= wcx <= e['x1'] and e['y0'] <= wcy <= e['y1']
        for e in excluded_areas
    )
    if already_excluded:
        continue
    # 用文字位置向外扩展建排除区域
    excluded_areas.append({
        'x0': wx0 - 50, 'y0': wy0 - 50,
        'x1': wx1 + 50, 'y1': wy1 + 50,
    })
    text_excluded_count += 1

print(f"文字位置排除区域：{text_excluded_count} 个")
print(f"排除区域总计：{len(excluded_areas)} 个")

print(f"识别到 {len(sous)} 个 SOU：")
for s in sous:
    print(f"  {s['name']:20} bbox:({s['x0']:.0f},{s['y0']:.0f})->({s['x1']:.0f},{s['y1']:.0f})  h_segs:{len(s['h_segs'])} v_segs:{len(s['v_segs'])}")

# ── 找相邻 SOU 对 ─────────────────────────────────────
pairs = []
for i in range(len(sous)):
    for j in range(i+1, len(sous)):
        p1 = shp_box(sous[i]['x0'], sous[i]['y0'], sous[i]['x1'], sous[i]['y1'])
        p2 = shp_box(sous[j]['x0'], sous[j]['y0'], sous[j]['x1'], sous[j]['y1'])
        dist = p1.distance(p2)
        if dist < ADJACENCY_DIST:
            pairs.append({'i': i, 'j': j, 'dist': round(dist, 2)})

print(f"找到 {len(pairs)} 对相邻 SOU")

# ── 识别 CIRCULATION 区域 ────────────────────────────
circulation_color  = None
circulation_areas  = []
for d in drawings:
    if not d.get('fill') or d['fill'] in [(1,1,1), (0,0,0)]:
        continue
    r = d['rect']
    if r.width < 50 or r.height < 50:
        continue
    area_words = page.get_text('words', clip=r)
    has_circ = any(
        any(kw in w[4].upper() for kw in CIRCULATION_KEYWORDS)
        for w in area_words
    )
    if has_circ:
        circulation_color = list(d['fill'])
        break

if circulation_color:
    for d in drawings:
        if not d.get('fill') or list(d['fill']) != circulation_color:
            continue
        r = d['rect']
        if r.width < 50 or r.height < 50:
            continue
        circulation_areas.append({'x0': r.x0, 'y0': r.y0, 'x1': r.x1, 'y1': r.y1})
    print(f"找到 {len(circulation_areas)} 个 CIRCULATION 区域")
else:
    print("未找到 CIRCULATION 区域（该图纸可能无走廊填充色）")

# ── 输出 JSON ─────────────────────────────────────────
out = {
    'pdf_path':          path,
    'page_width':        page.rect.width,
    'page_height':       page.rect.height,
    'sous':              sous,
    'pairs':             pairs,
    'excluded_areas':    excluded_areas,
    'circulation_areas': circulation_areas,
}

json_path = f"data/projects/{project_name}/sous_data.json"
with open(json_path, 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, indent=2)

print(f"\n已保存：{json_path}")
