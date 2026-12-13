"""Pen marks on an annotated page: the annotated render minus the original render, sorted by color.

The tablet exports the original PDF page with the ink drawn over it, so whatever differs from the PDF we sent is ink.
1. same size (resize), small shift corrected (phase correlation);
2. pixels that differ from the original; color from HSV of the annotated page: red (corrections), blue (comments),
   anything else (black, grey, highlighter…) = « autre », never interpreted blindly;
3. strokes close to each other are grouped into one mark (dilation), tiny specks dropped.
Coordinates of a mark: PDF points, origin at the top left (same as the page map).
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image, ImageDraw

RED, BLUE, BLACK, OTHER = "rouge", "bleu", "noir", "autre"  # red and black = corrections
GUIDE = (0, 170, 70)  # label color drawn for Claude: green, never a pen color of the user


@dataclass
class Mark:
    id: str
    color: str
    x0: float
    y0: float
    x1: float
    y1: float
    pixels: int

    def box(self) -> tuple[float, float, float, float]:
        return self.x0, self.y0, self.x1, self.y1


def _align(orig: np.ndarray, ann: np.ndarray) -> np.ndarray:
    if ann.shape[:2] != orig.shape[:2]:
        ann = cv2.resize(ann, (orig.shape[1], orig.shape[0]), interpolation=cv2.INTER_AREA)
    g1 = cv2.cvtColor(orig, cv2.COLOR_RGB2GRAY).astype(np.float32)
    g2 = cv2.cvtColor(ann, cv2.COLOR_RGB2GRAY).astype(np.float32)
    try:
        (dx, dy), response = cv2.phaseCorrelate(g1, g2)
    except cv2.error:
        return ann
    if response > 0.05 and (abs(dx) > 0.5 or abs(dy) > 0.5) and abs(dx) < 40 and abs(dy) < 40:
        m = np.float32([[1, 0, -dx], [0, 1, -dy]])
        ann = cv2.warpAffine(ann, m, (ann.shape[1], ann.shape[0]), borderValue=(255, 255, 255))
    return ann


def color_masks(orig: np.ndarray, ann: np.ndarray) -> dict[str, np.ndarray]:
    diff = cv2.absdiff(orig, ann).max(axis=2)
    hsv = cv2.cvtColor(ann, cv2.COLOR_RGB2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    changed = diff > 50
    red = changed & ((h <= 10) | (h >= 170)) & (s >= 80) & (v >= 60)
    blue = changed & (h >= 95) & (h <= 135) & (s >= 70) & (v >= 40)
    black = (diff > 90) & (v <= 110) & (s <= 90) & ~red & ~blue  # black / dark grey pen (corrections, like red)
    other = (diff > 90) & ~red & ~blue & ~black
    k2 = np.ones((2, 2), np.uint8)
    return {RED: cv2.morphologyEx(red.astype(np.uint8), cv2.MORPH_OPEN, k2),
            BLUE: cv2.morphologyEx(blue.astype(np.uint8), cv2.MORPH_OPEN, k2),
            BLACK: cv2.morphologyEx(black.astype(np.uint8), cv2.MORPH_OPEN, k2),
            OTHER: cv2.morphologyEx(other.astype(np.uint8), cv2.MORPH_OPEN, k2)}


def detect(orig_img: Image.Image, ann_img: Image.Image, dpi: int) -> list[Mark]:
    orig = np.asarray(orig_img.convert("RGB"))
    ann = _align(orig, np.asarray(ann_img.convert("RGB")))
    scale = 72 / dpi
    join = max(3, int(dpi * 0.10))  # ≈ 2.5 mm: the letters of a handwritten word, an arrow and its head
    min_px = max(8, int((dpi / 50) ** 2))
    marks: list[Mark] = []
    for color, mask in color_masks(orig, ann).items():
        if not mask.any():
            continue
        grown = cv2.dilate(mask, np.ones((join, join), np.uint8))
        n, labels, stats, _ = cv2.connectedComponentsWithStats(grown, connectivity=8)
        for i in range(1, n):
            comp = (labels == i) & (mask > 0)
            count = int(comp.sum())
            if count < min_px * (3 if color in (OTHER, BLACK) else 1):
                continue
            ys, xs = np.nonzero(comp)
            marks.append(Mark("", color, float(xs.min() * scale), float(ys.min() * scale),
                              float((xs.max() + 1) * scale), float((ys.max() + 1) * scale), count))
    marks.sort(key=lambda m: (round(m.y0 / 6), m.x0))
    for i, m in enumerate(marks, 1):
        m.id = f"M{i}"
    return marks


def crop(img: Image.Image, mark: Mark, dpi: int, margin_pt: float = 28) -> Image.Image:
    s = dpi / 72
    x0, y0 = max(0, int((mark.x0 - margin_pt) * s)), max(0, int((mark.y0 - margin_pt) * s))
    x1, y1 = min(img.width, int((mark.x1 + margin_pt) * s)), min(img.height, int((mark.y1 + margin_pt) * s))
    return img.crop((x0, y0, x1, y1))


def overlay(img: Image.Image, marks: list[Mark], dpi: int) -> Image.Image:
    """Annotated page with a thin green box and the id of each mark (what Claude refers to)."""
    out = img.convert("RGB").copy()
    d = ImageDraw.Draw(out)
    s = dpi / 72
    for m in marks:
        box = (m.x0 * s - 3, m.y0 * s - 3, m.x1 * s + 3, m.y1 * s + 3)
        d.rectangle(box, outline=GUIDE, width=1)
        d.text((box[0], max(0, box[1] - 11)), m.id, fill=GUIDE)
    return out
