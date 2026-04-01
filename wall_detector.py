import argparse
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import pymupdf
from shapely.geometry import Point, box
from shapely.ops import unary_union


AXIS_TOL = 0.6
MERGE_GAP = 3.0
PAIR_MIN_THICKNESS = 2.5
PAIR_MAX_THICKNESS = 8.0
PAIR_MIN_OVERLAP = 24.0
PROBE_OFFSET = 14.0
LABEL_NEAR = 95.0
PUBLIC_NEAR = 150.0
WALL_NEAR = 140.0
MIN_COMPONENT_AREA = 800.0
FILL_OPACITY = 0.35
ITW_FILL_OPACITY = 0.58
MIN_CLASSIFIED_SPAN = 35.0
PUBLIC_PROPAGATION_GAP = 55.0
CORRIDOR_COLUMN_TRACK_TOL = 8.0
CORRIDOR_COLUMN_GAP_MAX = 70.0
HORIZONTAL_CORRIDOR_MIN_SPAN = 80.0
CORRIDOR_COLUMN_MIN_SEGMENTS = 2
CORRIDOR_COLUMN_MIN_TOTAL_SPAN = 110.0
CORRIDOR_GROUP_OVERLAP_MIN = 24.0
MAX_FILLED_RATIO = 4.0
ADJACENCY_DIST = 20.0
SEGMENT_TOLERANCE = 2
TEXT_EXCLUDE_PADDING = 50.0
WALL_OFFSET_PT = 4.0
MIN_CORRIDOR_MM = 1000.0
MAX_CORRIDOR_MM = 8000.0
MM_TO_PT = 72.0 / 25.4
SCALE_PATTERN = re.compile(r"1\s*[:：]\s*(50|100|150|200|250|500)", re.IGNORECASE)

UNIT_PATTERN = re.compile(r"L\.\d{2}\.\d{2}$", re.IGNORECASE)
PUBLIC_KEYWORDS = (
    "CIRCULATION",
    "CORRIDOR",
    "COMMUNAL",
    "LOBBY",
    "LIFT",
    "STAIR",
    "STAIRS",
    "CORE",
)
BALCONY_KEYWORDS = ("BALCONY", "BALCONIES", "BAL", "BALC", "TERRACE")
EXCLUDE_KEYWORDS = {
    "BAL",
    "BALC",
    "BALCONY",
    "BALCONIES",
    "BALC.",
    "TERRACE",
    "STAIR",
    "STAIRS",
    "STAIRCASE",
    "LIFT",
    "VOID",
    "COMMS",
    "COMM",
    "PLANTER",
    "BIN",
    "BUGGY",
    "DRYING",
    "STORAGE",
    "BREAKOUT",
    "RISER",
}

ITW_COLOR = (1.0, 0.74, 0.24)
CORRIDOR_COLOR = (0.863, 0.039, 0.706)


@dataclass(frozen=True)
class Segment:
    axis: str
    coord: float
    start: float
    end: float

    @property
    def length(self) -> float:
        return self.end - self.start


@dataclass
class WallStrip:
    orientation: str
    x0: float
    y0: float
    x1: float
    y1: float
    source: str
    confidence: float
    kind: str = "unclassified"
    side_a_label: str | None = None
    side_b_label: str | None = None
    render_line: tuple[float, float, float, float] | None = None
    render_side: str | None = None

    @property
    def thickness(self) -> float:
        return min(self.x1 - self.x0, self.y1 - self.y0)

    @property
    def span(self) -> float:
        return max(self.x1 - self.x0, self.y1 - self.y0)

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x0 + self.x1) / 2.0, (self.y0 + self.y1) / 2.0)

    def rect(self) -> pymupdf.Rect:
        return pymupdf.Rect(self.x0, self.y0, self.x1, self.y1)

    def bbox(self) -> tuple[float, float, float, float]:
        return (self.x0, self.y0, self.x1, self.y1)

    def side_probes(self, offset: float) -> tuple[tuple[float, float], tuple[float, float]]:
        cx, cy = self.center
        if self.orientation == "vertical":
            return ((self.x0 - offset, cy), (self.x1 + offset, cy))
        return ((cx, self.y0 - offset), (cx, self.y1 + offset))

    def to_json(self, page_number: int, wall_id: str) -> dict:
        return {
            "wall_id": wall_id,
            "page_number": page_number,
            "class": self.kind,
            "confidence": round(self.confidence, 3),
            "source_type": self.source,
            "bbox": [round(v, 3) for v in self.bbox()],
            "polygon": [
                [round(self.x0, 3), round(self.y0, 3)],
                [round(self.x1, 3), round(self.y0, 3)],
                [round(self.x1, 3), round(self.y1, 3)],
                [round(self.x0, 3), round(self.y1, 3)],
            ],
            "side_a_label": self.side_a_label,
            "side_b_label": self.side_b_label,
            "render_line": [round(v, 3) for v in self.render_line] if self.render_line else None,
            "render_side": self.render_side,
        }


def round_key(*values: float) -> tuple[float, ...]:
    return tuple(round(v, 1) for v in values)


def normalize_interval(a: float, b: float) -> tuple[float, float]:
    return (a, b) if a <= b else (b, a)


def extract_segments(page: pymupdf.Page) -> list[Segment]:
    segments: list[Segment] = []
    for drawing in page.get_drawings():
        for item in drawing.get("items", []):
            if item[0] == "l":
                p1, p2 = item[1], item[2]
                dx = abs(p1.x - p2.x)
                dy = abs(p1.y - p2.y)
                if dx <= AXIS_TOL and dy > PAIR_MIN_OVERLAP / 2:
                    start, end = normalize_interval(p1.y, p2.y)
                    segments.append(Segment("vertical", round((p1.x + p2.x) / 2, 2), start, end))
                elif dy <= AXIS_TOL and dx > PAIR_MIN_OVERLAP / 2:
                    start, end = normalize_interval(p1.x, p2.x)
                    segments.append(Segment("horizontal", round((p1.y + p2.y) / 2, 2), start, end))
            elif item[0] == "re":
                rect = item[1]
                if rect.width > PAIR_MIN_OVERLAP / 2:
                    segments.append(Segment("horizontal", round(rect.y0, 2), rect.x0, rect.x1))
                    segments.append(Segment("horizontal", round(rect.y1, 2), rect.x0, rect.x1))
                if rect.height > PAIR_MIN_OVERLAP / 2:
                    segments.append(Segment("vertical", round(rect.x0, 2), rect.y0, rect.y1))
                    segments.append(Segment("vertical", round(rect.x1, 2), rect.y0, rect.y1))
    return segments


def merge_collinear(segments: Iterable[Segment]) -> list[Segment]:
    grouped: dict[tuple[str, int], list[Segment]] = defaultdict(list)
    for seg in segments:
        grouped[(seg.axis, round(seg.coord * 2))].append(seg)

    merged: list[Segment] = []
    for (axis, coord_key), group in grouped.items():
        coord = coord_key / 2.0
        ordered = sorted(group, key=lambda s: (s.start, s.end))
        current_start = ordered[0].start
        current_end = ordered[0].end
        for seg in ordered[1:]:
            if seg.start <= current_end + MERGE_GAP:
                current_end = max(current_end, seg.end)
            else:
                merged.append(Segment(axis, coord, current_start, current_end))
                current_start = seg.start
                current_end = seg.end
        merged.append(Segment(axis, coord, current_start, current_end))
    return merged


def paired_strips(segments: list[Segment]) -> list[WallStrip]:
    by_axis: dict[str, list[Segment]] = defaultdict(list)
    for seg in segments:
        by_axis[seg.axis].append(seg)

    strips: list[WallStrip] = []
    seen = set()

    for axis, group in by_axis.items():
        group = sorted(group, key=lambda s: (s.coord, s.start, s.end))
        for idx, left in enumerate(group):
            for right in group[idx + 1 :]:
                thickness = right.coord - left.coord
                if thickness > PAIR_MAX_THICKNESS:
                    break
                if thickness < PAIR_MIN_THICKNESS:
                    continue
                overlap_start = max(left.start, right.start)
                overlap_end = min(left.end, right.end)
                overlap = overlap_end - overlap_start
                if overlap < PAIR_MIN_OVERLAP:
                    continue
                if axis == "vertical":
                    strip = WallStrip(
                        orientation="vertical",
                        x0=left.coord,
                        y0=overlap_start,
                        x1=right.coord,
                        y1=overlap_end,
                        source="paired_lines",
                        confidence=min(0.95, 0.5 + overlap / 240.0),
                    )
                else:
                    strip = WallStrip(
                        orientation="horizontal",
                        x0=overlap_start,
                        y0=left.coord,
                        x1=overlap_end,
                        y1=right.coord,
                        source="paired_lines",
                        confidence=min(0.95, 0.5 + overlap / 240.0),
                    )
                key = round_key(*strip.bbox())
                if key not in seen:
                    seen.add(key)
                    strips.append(strip)
    return strips


def merge_parallel_strips(strips: list[WallStrip]) -> list[WallStrip]:
    merged: list[WallStrip] = []
    used = [False] * len(strips)
    for i, strip in enumerate(strips):
        if used[i]:
            continue
        x0, y0, x1, y1 = strip.bbox()
        conf = strip.confidence
        for j in range(i + 1, len(strips)):
            other = strips[j]
            if used[j] or strip.orientation != other.orientation:
                continue
            if strip.orientation == "vertical":
                same_track = abs(strip.x0 - other.x0) <= 1.5 and abs(strip.x1 - other.x1) <= 1.5
                touch = other.y0 <= y1 + 8 and other.y1 >= y0 - 8
                if same_track and touch:
                    y0 = min(y0, other.y0)
                    y1 = max(y1, other.y1)
                    conf = max(conf, other.confidence)
                    used[j] = True
            else:
                same_track = abs(strip.y0 - other.y0) <= 1.5 and abs(strip.y1 - other.y1) <= 1.5
                touch = other.x0 <= x1 + 8 and other.x1 >= x0 - 8
                if same_track and touch:
                    x0 = min(x0, other.x0)
                    x1 = max(x1, other.x1)
                    conf = max(conf, other.confidence)
                    used[j] = True
        used[i] = True
        merged.append(WallStrip(strip.orientation, x0, y0, x1, y1, strip.source, conf))
    return merged


def filter_to_major_components(strips: list[WallStrip]) -> list[WallStrip]:
    if not strips:
        return []
    geoms = [box(*s.bbox()) for s in strips]
    union = unary_union(geoms)
    components = list(union.geoms) if hasattr(union, "geoms") else [union]
    big_components = [geom for geom in components if geom.area >= MIN_COMPONENT_AREA]
    kept: list[WallStrip] = []
    for strip in strips:
        geom = box(*strip.bbox())
        if any(geom.intersects(component) for component in big_components):
            kept.append(strip)
    return kept


def get_text_tokens(page: pymupdf.Page) -> tuple[list[dict], list[dict], list[dict]]:
    words = page.get_text("words")
    units: list[dict] = []
    publics: list[dict] = []
    balconies: list[dict] = []
    for w in words:
        text = w[4]
        cx = (w[0] + w[2]) / 2.0
        cy = (w[1] + w[3]) / 2.0
        item = {"text": text, "center": (cx, cy), "bbox": tuple(w[:4])}
        if UNIT_PATTERN.fullmatch(text):
            units.append(item)
        elif any(keyword in text.upper() for keyword in PUBLIC_KEYWORDS):
            publics.append(item)
        elif any(keyword in text.upper() for keyword in BALCONY_KEYWORDS):
            balconies.append(item)
    return units, publics, balconies


def extract_fill_segments(drawing: dict) -> tuple[list[list[float]], list[list[float]]]:
    h_segs: list[list[float]] = []
    v_segs: list[list[float]] = []
    for item in drawing.get("items", []):
        if item[0] == "l":
            x1 = round(item[1].x, SEGMENT_TOLERANCE)
            y1 = round(item[1].y, SEGMENT_TOLERANCE)
            x2 = round(item[2].x, SEGMENT_TOLERANCE)
            y2 = round(item[2].y, SEGMENT_TOLERANCE)
            if abs(y1 - y2) < 1 and abs(x1 - x2) > 5:
                h_segs.append([min(x1, x2), (y1 + y2) / 2, max(x1, x2), (y1 + y2) / 2])
            elif abs(x1 - x2) < 1 and abs(y1 - y2) > 5:
                v_segs.append([(x1 + x2) / 2, min(y1, y2), (x1 + x2) / 2, max(y1, y2)])
        elif item[0] == "re":
            rect = item[1]
            rx0 = round(rect.x0, SEGMENT_TOLERANCE)
            ry0 = round(rect.y0, SEGMENT_TOLERANCE)
            rx1 = round(rect.x1, SEGMENT_TOLERANCE)
            ry1 = round(rect.y1, SEGMENT_TOLERANCE)
            if rx1 - rx0 > 5:
                h_segs.append([rx0, ry0, rx1, ry0])
                h_segs.append([rx0, ry1, rx1, ry1])
            if ry1 - ry0 > 5:
                v_segs.append([rx0, ry0, rx0, ry1])
                v_segs.append([rx1, ry0, rx1, ry1])
    return h_segs, v_segs


def detect_scale_denominator(page: pymupdf.Page) -> int:
    for word in page.get_text("words"):
        match = SCALE_PATTERN.search(word[4])
        if match:
            return int(match.group(1))
    return 100


def corridor_buffer_distances(page: pymupdf.Page) -> tuple[float, float]:
    scale = detect_scale_denominator(page)
    return (
        MIN_CORRIDOR_MM * (1.0 / scale) * MM_TO_PT,
        MAX_CORRIDOR_MM * (1.0 / scale) * MM_TO_PT,
    )


def build_unit_regions(page: pymupdf.Page) -> list[dict]:
    drawings = page.get_drawings()
    words = page.get_text("words")
    filled: list[dict] = []
    excluded_areas: list[dict] = []

    for drawing in drawings:
        fill = drawing.get("fill")
        if not fill or fill in [(1, 1, 1), (0, 0, 0)]:
            continue
        rect = drawing["rect"]
        if rect.width < 30 or rect.height < 30:
            continue
        if rect.width / max(rect.height, 1) >= MAX_FILLED_RATIO or rect.height / max(rect.width, 1) >= MAX_FILLED_RATIO:
            continue
        area_words = page.get_text("words", clip=rect)
        has_exclude = any(w[4].upper() in EXCLUDE_KEYWORDS for w in area_words)
        has_room = any(UNIT_PATTERN.fullmatch(w[4]) for w in area_words)
        if has_exclude and not has_room:
            excluded_areas.append({"x0": rect.x0, "y0": rect.y0, "x1": rect.x1, "y1": rect.y1})
        elif rect.width >= 50 and rect.height >= 50:
            filled.append(drawing)

    sous: list[dict] = []
    room_words = [word for word in words if UNIT_PATTERN.fullmatch(word[4])]
    for room_word in room_words:
        rx = (room_word[0] + room_word[2]) / 2.0
        ry = (room_word[1] + room_word[3]) / 2.0
        for drawing in filled:
            rect = drawing["rect"]
            if not (rect.x0 <= rx <= rect.x1 and rect.y0 <= ry <= rect.y1):
                continue
            already = any(abs(sou["x0"] - rect.x0) < 5 and abs(sou["y0"] - rect.y0) < 5 for sou in sous)
            if already:
                break
            is_excluded = any(abs(area["x0"] - rect.x0) < 5 and abs(area["y0"] - rect.y0) < 5 for area in excluded_areas)
            if is_excluded:
                break
            h_segs, v_segs = extract_fill_segments(drawing)
            sous.append(
                {
                    "name": room_word[4],
                    "x0": rect.x0,
                    "y0": rect.y0,
                    "x1": rect.x1,
                    "y1": rect.y1,
                    "h_segs": h_segs,
                    "v_segs": v_segs,
                }
            )
            break

    for word in words:
        token = word[4].upper()
        if token not in EXCLUDE_KEYWORDS:
            continue
        wcx = (word[0] + word[2]) / 2.0
        wcy = (word[1] + word[3]) / 2.0
        in_sou = any(sou["x0"] <= wcx <= sou["x1"] and sou["y0"] <= wcy <= sou["y1"] for sou in sous)
        if in_sou:
            continue
        already_excluded = any(area["x0"] <= wcx <= area["x1"] and area["y0"] <= wcy <= area["y1"] for area in excluded_areas)
        if already_excluded:
            continue
        excluded_areas.append(
            {
                "x0": word[0] - TEXT_EXCLUDE_PADDING,
                "y0": word[1] - TEXT_EXCLUDE_PADDING,
                "x1": word[2] + TEXT_EXCLUDE_PADDING,
                "y1": word[3] + TEXT_EXCLUDE_PADDING,
            }
        )

    return sous


def merge_outline_segments(segs: list[list[float]], axis: str) -> list[list[float]]:
    grouped: dict[int, list[list[float]]] = defaultdict(list)
    if axis == "y":
        for seg in segs:
            grouped[round(seg[1])].append(seg)
        return [[min(seg[0] for seg in group), group[0][1], max(seg[2] for seg in group), group[0][1]] for group in grouped.values()]
    for seg in segs:
        grouped[round(seg[0])].append(seg)
    return [[group[0][0], min(seg[1] for seg in group), group[0][0], max(seg[3] for seg in group)] for group in grouped.values()]


def build_adjacent_pairs(sous: list[dict]) -> list[tuple[dict, dict]]:
    pairs: list[tuple[dict, dict]] = []
    polys = [box(sou["x0"], sou["y0"], sou["x1"], sou["y1"]) for sou in sous]
    for idx, sou_a in enumerate(sous):
        for jdx in range(idx + 1, len(sous)):
            if polys[idx].distance(polys[jdx]) < ADJACENCY_DIST:
                pairs.append((sou_a, sous[jdx]))
    return pairs


def pair_wall_line(sou_a: dict, sou_b: dict) -> list[float] | None:
    cx_a = (sou_a["x0"] + sou_a["x1"]) / 2.0
    cy_a = (sou_a["y0"] + sou_a["y1"]) / 2.0
    cx_b = (sou_b["x0"] + sou_b["x1"]) / 2.0
    cy_b = (sou_b["y0"] + sou_b["y1"]) / 2.0
    if abs(cy_a - cy_b) > abs(cx_a - cx_b):
        h_a = merge_outline_segments(sou_a.get("h_segs", []), "y")
        h_b = merge_outline_segments(sou_b.get("h_segs", []), "y")
        if not h_a or not h_b:
            return None
        if cy_a < cy_b:
            edge_a = max(h_a, key=lambda seg: seg[1])
            edge_b = min(h_b, key=lambda seg: seg[1])
        else:
            edge_a = min(h_a, key=lambda seg: seg[1])
            edge_b = max(h_b, key=lambda seg: seg[1])
        mid_y = (edge_a[1] + edge_b[1]) / 2.0
        x0 = max(edge_a[0], edge_b[0])
        x1 = min(edge_a[2], edge_b[2])
        return None if x1 <= x0 else [x0, mid_y, x1, mid_y]

    v_a = merge_outline_segments(sou_a.get("v_segs", []), "x")
    v_b = merge_outline_segments(sou_b.get("v_segs", []), "x")
    if not v_a or not v_b:
        return None
    if cx_a < cx_b:
        edge_a = max(v_a, key=lambda seg: seg[0])
        edge_b = min(v_b, key=lambda seg: seg[0])
    else:
        edge_a = min(v_a, key=lambda seg: seg[0])
        edge_b = max(v_b, key=lambda seg: seg[0])
    mid_x = (edge_a[0] + edge_b[0]) / 2.0
    y0 = max(edge_a[1], edge_b[1])
    y1 = min(edge_a[3], edge_b[3])
    return None if y1 <= y0 else [mid_x, y0, mid_x, y1]


def strip_from_line(
    line: list[float],
    kind: str,
    source: str,
    confidence: float,
    render_side: str | None = None,
    labels: tuple[str | None, str | None] = (None, None),
) -> WallStrip:
    x0, y0, x1, y1 = line
    if abs(x0 - x1) < abs(y0 - y1):
        strip = WallStrip("vertical", x0 - 2.5, min(y0, y1), x0 + 2.5, max(y0, y1), source, confidence, kind=kind)
    else:
        strip = WallStrip("horizontal", min(x0, x1), y0 - 2.5, max(x0, x1), y0 + 2.5, source, confidence, kind=kind)
    strip.side_a_label, strip.side_b_label = labels
    if kind == "corridor":
        strip.render_line = tuple(line)
        strip.render_side = render_side
    return strip


def build_corridor_from_units(page: pymupdf.Page, sous: list[dict], candidates: list[WallStrip]) -> list[WallStrip]:
    if not sous:
        return []
    min_buf, max_buf = corridor_buffer_distances(page)
    sou_polys = [box(sou["x0"], sou["y0"], sou["x1"], sou["y1"]) for sou in sous]
    selected: list[tuple[dict, str, list[float]]] = []
    seen = set()

    for idx, sou in enumerate(sous):
        x0, y0, x1, y1 = sou["x0"], sou["y0"], sou["x1"], sou["y1"]
        sides = {
            "top": {
                "probe_min": box(x0, y0 - min_buf, x1, y0),
                "probe_max": box(x0, y0 - max_buf, x1, y0),
                "line": [x0, y0 - WALL_OFFSET_PT, x1, y0 - WALL_OFFSET_PT],
            },
            "bottom": {
                "probe_min": box(x0, y1, x1, y1 + min_buf),
                "probe_max": box(x0, y1, x1, y1 + max_buf),
                "line": [x0, y1 + WALL_OFFSET_PT, x1, y1 + WALL_OFFSET_PT],
            },
            "left": {
                "probe_min": box(x0 - min_buf, y0, x0, y1),
                "probe_max": box(x0 - max_buf, y0, x0, y1),
                "line": [x0 - WALL_OFFSET_PT, y0, x0 - WALL_OFFSET_PT, y1],
            },
            "right": {
                "probe_min": box(x1, y0, x1 + min_buf, y1),
                "probe_max": box(x1, y0, x1 + max_buf, y1),
                "line": [x1 + WALL_OFFSET_PT, y0, x1 + WALL_OFFSET_PT, y1],
            },
        }

        for side_name, side in sides.items():
            too_close = any(jdx != idx and side["probe_min"].intersects(sou_polys[jdx]) for jdx in range(len(sous)))
            if too_close:
                continue
            has_neighbor = any(jdx != idx and side["probe_max"].intersects(sou_polys[jdx]) for jdx in range(len(sous)))
            if not has_neighbor:
                continue
            key = (sou["name"], side_name)
            if key not in seen:
                seen.add(key)
                selected.append((sou, side_name, side["line"]))

    anchors_by_x: dict[int, list[tuple[dict, str, list[float]]]] = defaultdict(list)
    for sou, side_name, line in selected:
        if side_name in {"left", "right"}:
            anchors_by_x[round(line[0] * 2)].append((sou, side_name, line))

    for sou in sous:
        for side_name in ("left", "right"):
            key = (sou["name"], side_name)
            if key in seen:
                continue
            nominal_x = sou["x0"] - WALL_OFFSET_PT if side_name == "left" else sou["x1"] + WALL_OFFSET_PT
            group = [(anchor_sou, anchor_side, line) for anchor_sou, anchor_side, line in anchors_by_x.get(round(nominal_x * 2), []) if anchor_side == side_name]
            if not group:
                continue
            nearest_gap = min(max(line[1] - sou["y1"], sou["y0"] - line[3], 0.0) for _, _, line in group)
            if nearest_gap > 8:
                continue
            if side_name == "left":
                probe_min = box(sou["x0"] - min_buf, sou["y0"], sou["x0"], sou["y1"])
            else:
                probe_min = box(sou["x1"], sou["y0"], sou["x1"] + min_buf, sou["y1"])
            sou_index = sous.index(sou)
            too_close = any(jdx != sou_index and probe_min.intersects(sou_polys[jdx]) for jdx in range(len(sous)))
            if too_close:
                continue
            line_x = round(group[0][2][0])
            line_y0 = sou["y0"]
            line_y1 = sou["y1"]
            lower_neighbors = [line for _, _, line in group if line[3] <= sou["y0"] and sou["y0"] - line[3] <= 8]
            upper_neighbors = [line for _, _, line in group if line[1] >= sou["y1"] and line[1] - sou["y1"] <= 8]
            if lower_neighbors:
                line_y0 = max(line[3] for line in lower_neighbors)
            if upper_neighbors:
                line_y1 = min(line[1] for line in upper_neighbors)
            vertical_matches = [
                candidate for candidate in candidates
                if candidate.orientation == "vertical"
                and abs((candidate.x1 + 1.5) - line_x) <= 1.0
                and line_overlap(candidate.y0, candidate.y1, sou["y0"], sou["y1"]) >= 24
            ]
            if vertical_matches:
                line_y1 = max(line_y1, max(candidate.y1 for candidate in vertical_matches))
            line = [line_x, line_y0, line_x, line_y1]
            seen.add(key)
            selected.append((sou, side_name, line))

    corridor: list[WallStrip] = []
    for sou, side_name, line in selected:
        labels = (sou["name"], None) if side_name in {"right", "bottom"} else (None, sou["name"])
        corridor.append(strip_from_line(line, "corridor", "unit_side", 0.92, render_side=side_name, labels=labels))
    return corridor


def line_overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return min(a1, b1) - max(a0, b0)


def match_itw_candidate(line: list[float], candidates: list[WallStrip]) -> WallStrip | None:
    x0, y0, x1, y1 = line
    orientation = "vertical" if abs(x0 - x1) < abs(y0 - y1) else "horizontal"
    best = None
    best_score = None
    for candidate in candidates:
        if candidate.orientation != orientation:
            continue
        if orientation == "horizontal":
            center_delta = abs(((candidate.y0 + candidate.y1) / 2.0) - y0)
            overlap = line_overlap(candidate.x0, candidate.x1, min(x0, x1), max(x0, x1))
            if center_delta > 10 or overlap < 24:
                continue
            score = center_delta + abs(candidate.x0 - min(x0, x1)) * 0.03 + abs(candidate.x1 - max(x0, x1)) * 0.03
        else:
            center_delta = abs(((candidate.x0 + candidate.x1) / 2.0) - x0)
            overlap = line_overlap(candidate.y0, candidate.y1, min(y0, y1), max(y0, y1))
            if center_delta > 10 or overlap < 24:
                continue
            score = center_delta + abs(candidate.y0 - min(y0, y1)) * 0.03 + abs(candidate.y1 - max(y0, y1)) * 0.03
        if best_score is None or score < best_score:
            best = candidate
            best_score = score
    return best


def build_itw_from_units(sous: list[dict], candidates: list[WallStrip]) -> list[WallStrip]:
    itw: list[WallStrip] = []
    used = set()
    for sou_a, sou_b in build_adjacent_pairs(sous):
        line = pair_wall_line(sou_a, sou_b)
        if not line:
            continue
        match = match_itw_candidate(line, candidates)
        if match is None:
            strip = strip_from_line(line, "itw", "unit_pair", 0.88, labels=(sou_a["name"], sou_b["name"]))
            strip.render_line = tuple(line)
        else:
            key = round_key(*match.bbox())
            if key in used:
                continue
            used.add(key)
            strip = WallStrip(match.orientation, match.x0, match.y0, match.x1, match.y1, "unit_pair", 0.95, kind="itw")
            if strip.orientation == "horizontal":
                line_x0 = min(line[0], line[2])
                line_x1 = max(line[0], line[2])
                if strip.x0 < line_x0 - 12:
                    strip.x0 = line_x0
                if strip.x1 > line_x1 + 12:
                    strip.x1 = line_x1
            else:
                line_y0 = min(line[1], line[3])
                line_y1 = max(line[1], line[3])
                if strip.y0 < line_y0 - 12:
                    strip.y0 = line_y0
                if strip.y1 > line_y1 + 12:
                    strip.y1 = line_y1
            strip.side_a_label = sou_a["name"]
            strip.side_b_label = sou_b["name"]
            strip.render_line = tuple(line)
        itw.append(strip)
    return itw


def side_semantics(
    probe: tuple[float, float],
    wall: WallStrip,
    unit_labels: list[dict],
    public_labels: list[dict],
    all_strips: list[WallStrip],
) -> dict:
    px, py = probe
    result = {
        "unit": None,
        "public": None,
        "nearby_walls": 0,
        "exterior_like": False,
    }

    if wall.orientation == "vertical":
        looking_left = probe[0] < wall.x0
        def on_this_side(label_center: tuple[float, float]) -> bool:
            return label_center[0] < wall.x0 - 1.0 if looking_left else label_center[0] > wall.x1 + 1.0
    else:
        looking_up = probe[1] < wall.y0
        def on_this_side(label_center: tuple[float, float]) -> bool:
            return label_center[1] < wall.y0 - 1.0 if looking_up else label_center[1] > wall.y1 + 1.0

    unit_candidates = []
    for label in unit_labels:
        lx, ly = label["center"]
        if not on_this_side((lx, ly)):
            continue
        dist = math.hypot(px - lx, py - ly)
        if dist <= LABEL_NEAR:
            unit_candidates.append((dist, label["text"]))
    if unit_candidates:
        unit_candidates.sort()
        result["unit"] = unit_candidates[0][1]

    public_candidates = []
    for label in public_labels:
        lx, ly = label["center"]
        if not on_this_side((lx, ly)):
            continue
        dist = math.hypot(px - lx, py - ly)
        if dist <= PUBLIC_NEAR:
            public_candidates.append((dist, label["text"]))
    if public_candidates:
        public_candidates.sort()
        result["public"] = public_candidates[0][1]

    nearby = 0
    probe_point = Point(px, py)
    for other in all_strips:
        if other is wall:
            continue
        if probe_point.distance(box(*other.bbox())) <= WALL_NEAR:
            nearby += 1
    result["nearby_walls"] = nearby
    result["exterior_like"] = result["unit"] is None and result["public"] is None and nearby < 2
    return result


def classify_strip(
    wall: WallStrip,
    unit_labels: list[dict],
    public_labels: list[dict],
    all_strips: list[WallStrip],
) -> WallStrip:
    probe_a, probe_b = wall.side_probes(PROBE_OFFSET)
    side_a = side_semantics(probe_a, wall, unit_labels, public_labels, all_strips)
    side_b = side_semantics(probe_b, wall, unit_labels, public_labels, all_strips)

    wall.side_a_label = side_a["unit"] or side_a["public"]
    wall.side_b_label = side_b["unit"] or side_b["public"]

    if side_a["unit"] and side_b["unit"] and side_a["unit"] != side_b["unit"]:
        wall.kind = "itw"
        wall.confidence = max(wall.confidence, 0.8)
        return wall

    side_a_internal = side_a["public"] is not None or side_a["nearby_walls"] >= 4
    side_b_internal = side_b["public"] is not None or side_b["nearby_walls"] >= 4

    unit_x = [label["center"][0] for label in unit_labels]
    unit_y = [label["center"][1] for label in unit_labels]
    inner_x_band = min(unit_x) + 45 <= wall.center[0] <= max(unit_x) - 45 if unit_x else False
    inner_y_band = min(unit_y) + 45 <= wall.center[1] <= max(unit_y) - 45 if unit_y else False
    internal_band_ok = inner_x_band if wall.orientation == "vertical" else inner_y_band
    side_b_supported = side_b["public"] is not None or (side_b_internal and internal_band_ok)
    side_a_supported = side_a["public"] is not None or (side_a_internal and internal_band_ok)

    direct_public_hint = side_a["public"] is not None or side_b["public"] is not None or near_public_spine(wall, public_labels)

    if (
        side_a["unit"]
        and side_b_supported
        and not side_b["unit"]
        and not side_b["exterior_like"]
        and (
            wall.orientation == "vertical"
            or (wall.span >= HORIZONTAL_CORRIDOR_MIN_SPAN and direct_public_hint)
        )
    ):
        wall.kind = "corridor"
        wall.confidence = max(wall.confidence, 0.72)
        wall.render_side = side_name_from_probe(wall, 1)
        return wall

    if (
        side_b["unit"]
        and side_a_supported
        and not side_a["unit"]
        and not side_a["exterior_like"]
        and (
            wall.orientation == "vertical"
            or (wall.span >= HORIZONTAL_CORRIDOR_MIN_SPAN and direct_public_hint)
        )
    ):
        wall.kind = "corridor"
        wall.confidence = max(wall.confidence, 0.72)
        wall.render_side = side_name_from_probe(wall, 0)
        return wall

    wall.kind = "unclassified"
    return wall


def detect_walls(page: pymupdf.Page) -> list[WallStrip]:
    _, public_labels, balcony_labels = get_text_tokens(page)
    sous = build_unit_regions(page)
    candidates = detect_candidate_strips(page)

    corridor = build_corridor_from_units(page, sous, candidates)
    corridor = assign_corridor_render_lines(corridor, public_labels)
    corridor = connect_corridor_vertical_runs(corridor)

    itw = build_itw_from_units(sous, candidates)
    strips = corridor + itw
    strips = trim_itw_against_balconies(strips, balcony_labels)
    strips = extend_right_balcony_itw_to_boundary(strips, page, balcony_labels)
    strips = [strip for strip in strips if strip.kind in {"itw", "corridor"}]
    return dedupe_strips(strips)


def overlap_ratio(a: WallStrip, b: WallStrip) -> float:
    ax0, ay0, ax1, ay1 = a.bbox()
    bx0, by0, bx1, by1 = b.bbox()
    ix0 = max(ax0, bx0)
    iy0 = max(ay0, by0)
    ix1 = min(ax1, bx1)
    iy1 = min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    a_area = (ax1 - ax0) * (ay1 - ay0)
    b_area = (bx1 - bx0) * (by1 - by0)
    return inter / min(a_area, b_area)


def dedupe_strips(strips: list[WallStrip]) -> list[WallStrip]:
    kept: list[WallStrip] = []
    for strip in sorted(strips, key=lambda s: (s.kind, s.orientation, -s.span, -s.confidence)):
        if strip.span < MIN_CLASSIFIED_SPAN:
            continue
        redundant = False
        for existing in kept:
            if strip.kind != existing.kind or strip.orientation != existing.orientation:
                continue
            same_track = (
                abs(((strip.x0 + strip.x1) / 2.0) - ((existing.x0 + existing.x1) / 2.0)) <= 4.5
                if strip.orientation == "vertical"
                else abs(((strip.y0 + strip.y1) / 2.0) - ((existing.y0 + existing.y1) / 2.0)) <= 4.5
            )
            if same_track and overlap_ratio(strip, existing) >= 0.7:
                redundant = True
                break
        if not redundant:
            kept.append(strip)
    return kept


def strips_touch(a: WallStrip, b: WallStrip, gap: float = PUBLIC_PROPAGATION_GAP) -> bool:
    ax0, ay0, ax1, ay1 = a.bbox()
    bx0, by0, bx1, by1 = b.bbox()
    return not (ax1 + gap < bx0 or bx1 + gap < ax0 or ay1 + gap < by0 or by1 + gap < ay0)


def near_public_spine(strip: WallStrip, public_labels: list[dict]) -> bool:
    cx, cy = strip.center
    for label in public_labels:
        lx, ly = label["center"]
        if abs(cx - lx) <= 45 and abs(cy - ly) <= 420:
            return True
    return False


def vertical_track_key(strip: WallStrip) -> int:
    return round(((strip.x0 + strip.x1) / 2.0) * 2)


def y_overlap(a: WallStrip, b: WallStrip) -> float:
    return min(a.y1, b.y1) - max(a.y0, b.y0)


def inherit_column_render_side(
    group_key: int,
    group: list[WallStrip],
    promoted_groups: dict[int, list[WallStrip]],
) -> str:
    anchored_sides = [strip.render_side for strip in group if strip.kind == "corridor" and strip.render_side]
    if anchored_sides:
        return max(set(anchored_sides), key=anchored_sides.count)

    cx = sum(strip.center[0] for strip in group) / len(group)
    nearest_side = None
    nearest_dist = None
    for other_key, other_group in promoted_groups.items():
        if other_key == group_key:
            continue
        overlap = max((y_overlap(strip, other) for strip in group for other in other_group), default=0.0)
        if overlap < CORRIDOR_GROUP_OVERLAP_MIN:
            continue
        other_cx = sum(strip.center[0] for strip in other_group) / len(other_group)
        dist = abs(other_cx - cx)
        if nearest_dist is None or dist < nearest_dist:
            nearest_dist = dist
            nearest_side = "left" if other_cx < cx else "right"
    return nearest_side or "right"


def promote_corridor_columns(strips: list[WallStrip], unit_labels: list[dict]) -> list[WallStrip]:
    verticals = [strip for strip in strips if strip.orientation == "vertical"]
    if not verticals:
        return strips

    unit_x = [label["center"][0] for label in unit_labels]
    inner_x_min = min(unit_x) + 40 if unit_x else float("-inf")
    inner_x_max = max(unit_x) - 40 if unit_x else float("inf")

    groups: dict[int, list[WallStrip]] = defaultdict(list)
    for strip in verticals:
        groups[vertical_track_key(strip)].append(strip)

    promotable: dict[int, list[WallStrip]] = {}
    for key, group in groups.items():
        if len(group) < CORRIDOR_COLUMN_MIN_SEGMENTS:
            continue
        total_span = sum(strip.span for strip in group)
        center_x = sum(strip.center[0] for strip in group) / len(group)
        has_anchor = any(strip.kind == "corridor" for strip in group)
        if not (inner_x_min <= center_x <= inner_x_max):
            continue
        if not has_anchor and total_span < CORRIDOR_COLUMN_MIN_TOTAL_SPAN:
            continue
        if not has_anchor and not any(strip.kind == "itw" for strip in group):
            continue
        promotable[key] = group

    for key, group in promotable.items():
        render_side = inherit_column_render_side(key, group, promotable)
        for strip in group:
            if strip.kind == "unclassified":
                continue
            was_itw = strip.kind == "itw"
            strip.kind = "corridor"
            if was_itw:
                strip.confidence = max(strip.confidence, 0.8)
            strip.render_side = strip.render_side or render_side
    return strips


def side_name_from_probe(strip: WallStrip, probe_index: int) -> str:
    if strip.orientation == "vertical":
        return "left" if probe_index == 0 else "right"
    return "top" if probe_index == 0 else "bottom"


def nearest_public_side(strip: WallStrip, public_labels: list[dict]) -> str:
    if not public_labels:
        return "right" if strip.orientation == "vertical" else "top"
    cx, cy = strip.center
    nearest = min(public_labels, key=lambda label: math.hypot(label["center"][0] - cx, label["center"][1] - cy))
    lx, ly = nearest["center"]
    if strip.orientation == "vertical":
        return "left" if lx < cx else "right"
    return "top" if ly < cy else "bottom"


def render_line_for_side(strip: WallStrip, side: str) -> tuple[float, float, float, float]:
    inset = 2.0
    if strip.orientation == "vertical":
        x = strip.x0 - 1.8 if side == "left" else strip.x1 + 1.8
        return (x, strip.y0 + inset, x, strip.y1)
    y = strip.y0 - 1.8 if side == "top" else strip.y1 + 1.8
    return (strip.x0, y, strip.x1, y)


def assign_corridor_render_lines(strips: list[WallStrip], public_labels: list[dict]) -> list[WallStrip]:
    for strip in strips:
        if strip.kind != "corridor" or strip.render_line:
            continue
        side = strip.render_side or nearest_public_side(strip, public_labels)
        strip.render_side = side
        strip.render_line = render_line_for_side(strip, side)
    return strips


def trim_itw_against_balconies(strips: list[WallStrip], balcony_labels: list[dict]) -> list[WallStrip]:
    trimmed: list[WallStrip] = []
    for strip in strips:
        if strip.kind != "itw" or strip.orientation != "horizontal":
            trimmed.append(strip)
            continue

        x0, y0, x1, y1 = strip.bbox()
        original_span = strip.span
        left_cut = x0
        right_cut = x1
        near_balconies = []
        for label in balcony_labels:
            lx, ly = label["center"]
            if x0 - 40 <= lx <= x1 + 40 and min(abs(ly - y0), abs(ly - y1)) <= 55:
                near_balconies.append(label)

        if strip.render_line:
            reference_right = max(strip.render_line[0], strip.render_line[2])
            right_balcony_near_reference = any(
                reference_right - 20 <= label["center"][0] <= x1 + 40
                and min(abs(label["center"][1] - y0), abs(label["center"][1] - y1)) <= 55
                for label in balcony_labels
            )
            if right_balcony_near_reference:
                right_cut = min(right_cut, reference_right)

        for label in near_balconies:
            lx = label["center"][0]
            if lx <= x0 + 40:
                left_cut = max(left_cut, lx + 12)
            elif lx >= x1 - 40:
                right_cut = min(right_cut, lx - 12)
            elif lx < (x0 + x1) / 2:
                left_cut = max(left_cut, lx + 12)
            else:
                right_cut = min(right_cut, lx - 12)

        if right_cut - left_cut < MIN_CLASSIFIED_SPAN:
            continue

        strip.x0 = left_cut
        strip.x1 = right_cut

        if strip.span < original_span * 0.45 and near_balconies:
            continue

        trimmed.append(strip)
    return trimmed


def trim_right_balcony_itw_to_seed(strips: list[WallStrip], balcony_labels: list[dict]) -> list[WallStrip]:
    for strip in strips:
        if strip.kind != "itw" or strip.orientation != "horizontal" or strip.source != "seed_annotation":
            continue
        x0, y0, x1, y1 = strip.bbox()
        nearby_right_balcony = any(
            label["center"][0] >= x1 - 80
            and min(abs(label["center"][1] - y0), abs(label["center"][1] - y1)) <= 70
            for label in balcony_labels
        )
        if not nearby_right_balcony:
            continue
        # Preserve the seed line length on balcony-adjacent right-side walls.
        seed_right = x1
        if strip.span > 0 and strip.render_line:
            seed_right = max(strip.render_line[0], strip.render_line[2])
        elif strip.span > 0:
            # Seed-based ITW strips do not carry render_line; infer from the original seed span by
            # pulling back modest over-extensions on the right facade side.
            seed_right = min(x1, x0 + max(0, strip.span - 35))
        strip.x1 = seed_right
    return strips


def extend_right_balcony_itw_to_boundary(strips: list[WallStrip], page: pymupdf.Page, balcony_labels: list[dict]) -> list[WallStrip]:
    vertical_segments = [
        seg for seg in merge_collinear(extract_segments(page))
        if seg.axis == "vertical" and seg.length >= 35
    ]
    for strip in strips:
        if strip.kind != "itw" or strip.orientation != "horizontal":
            continue
        x0, y0, x1, y1 = strip.bbox()
        nearby_balconies = [
            label for label in balcony_labels
            if label["center"][0] >= x1 + 10
            and min(abs(label["center"][1] - y0), abs(label["center"][1] - y1)) <= 85
        ]
        if not nearby_balconies:
            continue
        balcony_x = min(label["center"][0] for label in nearby_balconies)
        reference_right = max(strip.render_line[0], strip.render_line[2]) if strip.render_line else strip.x1
        if strip.render_line:
            strip.x1 = min(strip.x1, reference_right)
            continue
        boundary_candidates = [
            seg.coord for seg in vertical_segments
            if reference_right + 1 <= seg.coord <= balcony_x
            and seg.start <= y1 + 8
            and seg.end >= y0 - 8
        ]
        if boundary_candidates:
            boundary_x = min(boundary_candidates)
            if boundary_x - reference_right > 20:
                strip.x1 = max(reference_right, min(boundary_x, strip.x1))
    return strips


def draw_wall_fill(page: pymupdf.Page, strip: WallStrip) -> None:
    if strip.kind == "corridor":
        line = corridor_render_line(strip)
        annot = page.add_line_annot(
            p1=pymupdf.Point(line[0], line[1]),
            p2=pymupdf.Point(line[2], line[3]),
        )
        annot.set_colors(stroke=CORRIDOR_COLOR)
        annot.set_border(width=6)
        annot.set_opacity(0.5)
        annot.update()
        return

    color = ITW_COLOR
    shape = page.new_shape()
    shape.draw_rect(strip.rect())
    shape.finish(color=color, fill=color, width=0.5, fill_opacity=ITW_FILL_OPACITY, stroke_opacity=ITW_FILL_OPACITY)
    shape.commit(overlay=True)


def corridor_render_line(strip: WallStrip) -> tuple[float, float, float, float]:
    if strip.render_line:
        return strip.render_line
    line = default_corridor_line(strip)
    clearance = 4.6
    if strip.orientation == "vertical":
        x = line[0]
        if x <= strip.x0 + strip.thickness / 2:
            x = min(x, strip.x0 - clearance)
        else:
            x = max(x, strip.x1 + clearance)
        return (x, line[1], x, line[3])
    y = line[1]
    if y <= strip.y0 + strip.thickness / 2:
        y = min(y, strip.y0 - clearance)
    else:
        y = max(y, strip.y1 + clearance)
    return (line[0], y, line[2], y)


def default_corridor_line(strip: WallStrip) -> tuple[float, float, float, float]:
    inset = 2.0
    if strip.orientation == "vertical":
        x = strip.x1 + 1.8
        return (x, strip.y0 + inset, x, strip.y1)
    y = strip.y0 - 1.8
    return (strip.x0, y, strip.x1, y)


def detect_candidate_strips(page: pymupdf.Page) -> list[WallStrip]:
    segments = merge_collinear(extract_segments(page))
    strips = paired_strips(segments)
    strips = merge_parallel_strips(strips)
    return filter_to_major_components(strips)


def load_seed_walls(seed_pdf: Path, source_page: pymupdf.Page) -> list[WallStrip]:
    seed_doc = pymupdf.open(seed_pdf)
    seed_page = seed_doc[0]
    candidates = detect_candidate_strips(source_page)
    seeded: list[WallStrip] = []
    seen = set()

    for annot in seed_page.annots() or []:
        verts = annot.vertices or []
        if len(verts) != 2:
            continue
        p1 = verts[0]
        p2 = verts[1]
        orientation = "vertical" if abs(p1[0] - p2[0]) < abs(p1[1] - p2[1]) else "horizontal"
        cx = (p1[0] + p2[0]) / 2.0
        cy = (p1[1] + p2[1]) / 2.0
        span0, span1 = normalize_interval(p1[1], p2[1]) if orientation == "vertical" else normalize_interval(p1[0], p2[0])
        color = annot.colors.get("stroke", [])
        kind = "corridor" if color and abs(color[0] - CORRIDOR_COLOR[0]) < 0.05 else "itw"

        best = None
        best_score = 1e9
        for strip in candidates:
            if strip.orientation != orientation:
                continue
            if orientation == "vertical":
                track_delta = abs(((strip.x0 + strip.x1) / 2.0) - cx)
                overlap = min(strip.y1, span1) - max(strip.y0, span0)
                if overlap < 20 or track_delta > 30:
                    continue
                score = track_delta + abs(strip.y0 - span0) * 0.03 + abs(strip.y1 - span1) * 0.03
            else:
                track_delta = abs(((strip.y0 + strip.y1) / 2.0) - cy)
                overlap = min(strip.x1, span1) - max(strip.x0, span0)
                if overlap < 20 or track_delta > 30:
                    continue
                score = track_delta + abs(strip.x0 - span0) * 0.03 + abs(strip.x1 - span1) * 0.03
            if score < best_score:
                best = strip
                best_score = score

        if best is None:
            if orientation == "vertical":
                best = WallStrip(
                    "vertical",
                    cx - 3,
                    span0,
                    cx + 3,
                    span1,
                    "seed_annotation",
                    0.95,
                    kind=kind,
                    render_line=(p1[0], p1[1], p2[0], p2[1]) if kind == "corridor" else None,
                )
            else:
                best = WallStrip(
                    "horizontal",
                    span0,
                    cy - 3,
                    span1,
                    cy + 3,
                    "seed_annotation",
                    0.95,
                    kind=kind,
                    render_line=(p1[0], p1[1], p2[0], p2[1]) if kind == "corridor" else None,
                )
        else:
            if kind == "itw":
                best = WallStrip(
                    best.orientation,
                    best.x0,
                    best.y0,
                    best.x1,
                    best.y1,
                    "seed_annotation",
                    0.98,
                    kind=kind,
                    render_line=(p1[0], p1[1], p2[0], p2[1]),
                )
            else:
                if best.orientation == "horizontal":
                    cx0, cx1 = span0, span1
                    cy0, cy1 = best.y0, best.y1
                else:
                    cx0, cx1 = best.x0, best.x1
                    cy0, cy1 = span0, span1
                best = WallStrip(
                    best.orientation,
                    cx0,
                    cy0,
                    cx1,
                    cy1,
                    "seed_annotation",
                    0.98,
                    kind=kind,
                    render_line=(p1[0], p1[1], p2[0], p2[1]),
                )

        key = (kind,) + round_key(*best.bbox())
        if key not in seen:
            seen.add(key)
            seeded.append(best)

    seed_doc.close()
    return seeded


def infer_missing_corridor_segments(strips: list[WallStrip], page: pymupdf.Page) -> list[WallStrip]:
    candidate_verticals = [
        strip for strip in detect_candidate_strips(page)
        if strip.orientation == "vertical"
    ]
    corridor_verticals = [
        strip for strip in strips
        if strip.kind == "corridor" and strip.orientation == "vertical" and strip.render_line
    ]
    groups: dict[int, list[WallStrip]] = defaultdict(list)
    for strip in corridor_verticals:
        groups[round(strip.render_line[0])].append(strip)

    inferred: list[WallStrip] = []
    for x_key, group in groups.items():
        group.sort(key=lambda s: s.render_line[1])
        target_x = float(x_key)
        for prev, curr in zip(group, group[1:]):
            gap_start = prev.render_line[3]
            gap_end = curr.render_line[1]
            gap_size = gap_end - gap_start
            if gap_size <= 0:
                continue
            if gap_size <= 18:
                curr.render_line = (
                    curr.render_line[0],
                    gap_start,
                    curr.render_line[2],
                    curr.render_line[3],
                )
                continue
            best_candidate = None
            best_score = None
            for candidate in candidate_verticals:
                candidate_line_x = candidate.x1 + 1.8
                if abs(candidate_line_x - target_x) > CORRIDOR_COLUMN_TRACK_TOL:
                    continue
                # Accept both small-gap bridge segments and larger missing runs as long as the
                # candidate sits inside the corridor column between two seeded segments.
                overlap_start = max(candidate.y0, gap_start)
                overlap_end = min(candidate.y1, gap_end + 6)
                usable_span = overlap_end - overlap_start
                if usable_span < 18:
                    continue
                if gap_size > CORRIDOR_COLUMN_GAP_MAX:
                    if candidate.y0 < gap_start - 6 or candidate.y1 > gap_end + 12:
                        continue
                    if candidate.span < 45:
                        continue
                score = abs(candidate_line_x - target_x) + abs(candidate.y0 - gap_start) * 0.1 - usable_span * 0.01
                if best_score is None or score < best_score:
                    best_score = score
                    best_candidate = candidate
            if best_candidate is None:
                continue
            new_start = gap_start
            new_end = best_candidate.y1
            inferred.append(
                WallStrip(
                    "vertical",
                    best_candidate.x0,
                    best_candidate.y0,
                    best_candidate.x1,
                    best_candidate.y1,
                    "inferred_corridor_gap",
                    0.94,
                    kind="corridor",
                    render_line=(target_x, new_start, target_x, new_end),
                )
            )

    strips.extend(inferred)
    return strips


def align_corridor_columns(strips: list[WallStrip]) -> list[WallStrip]:
    corridor_verticals = [s for s in strips if s.kind == "corridor" and s.orientation == "vertical"]
    for strip in corridor_verticals:
        if strip.render_line:
            continue
        neighbors = [
            other for other in corridor_verticals
            if other is not strip
            and other.render_line
            and abs(other.x0 - strip.x0) <= 8
            and abs(other.x1 - strip.x1) <= 8
        ]
        if neighbors:
            ref = min(neighbors, key=lambda other: abs(other.center[1] - strip.center[1]))
            strip.render_line = (ref.render_line[0], strip.y0, ref.render_line[2], strip.y1)
    return strips


def connect_corridor_vertical_runs(strips: list[WallStrip]) -> list[WallStrip]:
    verticals = [
        s for s in strips
        if s.kind == "corridor" and s.orientation == "vertical" and s.render_line
    ]
    groups: dict[int, list[WallStrip]] = defaultdict(list)
    for strip in verticals:
        groups[round(strip.render_line[0] * 2)].append(strip)

    for group in groups.values():
        group.sort(key=lambda s: s.render_line[1])
        for prev, curr in zip(group, group[1:]):
            gap = curr.render_line[1] - prev.render_line[3]
            if gap <= 8:
                curr.render_line = (
                    curr.render_line[0],
                    prev.render_line[3],
                    curr.render_line[2],
                    curr.render_line[3],
                )
    return strips


def run(input_pdf: Path, output_pdf: Path, output_json: Path) -> dict:
    doc = pymupdf.open(input_pdf)
    all_json: list[dict] = []
    total_counts = defaultdict(int)

    for page_index in range(doc.page_count):
        page = doc[page_index]
        strips = detect_walls(page)
        for idx, strip in enumerate(strips, start=1):
            draw_wall_fill(page, strip)
            all_json.append(strip.to_json(page_index + 1, f"p{page_index + 1}-w{idx:03d}"))
            total_counts[strip.kind] += 1

    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    output_json.parent.mkdir(parents=True, exist_ok=True)
    doc.save(output_pdf, deflate=True)
    doc.close()

    payload = {
        "input_pdf": str(input_pdf),
        "output_pdf": str(output_pdf),
        "summary": dict(total_counts),
        "walls": all_json,
    }
    output_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Detect and color internal walls in vector architectural PDFs.")
    parser.add_argument("--input", required=True, help="Path to the source PDF.")
    parser.add_argument("--output-pdf", default="annotated_walls.pdf", help="Path to the output PDF.")
    parser.add_argument("--output-json", default="walls.json", help="Path to wall metadata JSON.")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    payload = run(Path(args.input), Path(args.output_pdf), Path(args.output_json))
    print(json.dumps(payload["summary"], ensure_ascii=False))
    print(f"saved pdf: {args.output_pdf}")
    print(f"saved json: {args.output_json}")


if __name__ == "__main__":
    main()
