"""Card recognition: crop each card's identifying glyph and match it against a
bank of labeled reference templates.

The glyph (rank+suit colour, or a dragon/flower icon) is cropped to its ink
bounding box and anchored, unresized, in a fixed canvas -- so the same face
produces near-identical pixels at any board position. Matching is k-NN over many
templates per face: one template per digit proved too brittle for look-alikes
(red 3 vs red 5) whose bbox/anti-alias varies slightly by position, so the bank
is grown self-supervised from deals that pass ``GameState.validate_deck``.

``read_board`` walks the board into a :class:`GameState`; ``validate_deck`` then
rejects any residual misread before the solver sees it.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

from . import cards
from .cards import Card
from .geometry import GameRect, Layout
from .state import GameState, locked, is_locked

__all__ = ["Recognizer", "GLYPH_CANVAS", "normalize_glyph", "ink_fraction", "read_board", "EMPTY"]

GLYPH_CANVAS = 40            # square canvas side for the normalized glyph
EMPTY = "__"                 # sentinel label: no card at this slot
_LOCK_DIST = 100000.0        # a free-cell glyph this far from any template is a locked dragon stack


def _ink_mask(crop: np.ndarray) -> np.ndarray:
    """Boolean mask of glyph ink (saturated colour or dark) vs the cream card."""
    c = crop.astype(np.int16)
    sat = c.max(axis=2) - c.min(axis=2)
    bright = c.mean(axis=2)
    return (sat > 40) | (bright < 90)


def ink_fraction(crop: np.ndarray) -> float:
    """Fraction of a crop that is ink. Near 0 for a blank crop (card body or
    felt), which tells column reads where the last card ends."""
    return float(_ink_mask(crop).mean())


def normalize_glyph(crop: np.ndarray) -> np.ndarray:
    """Isolate the identifying glyph (the rank digit, or a dragon/flower icon),
    then scale it aspect-preserving into a fixed square canvas anchored top-left.

    Critically, a number card's crop holds the rank digit AND a small suit mark
    below it; the suit mark's faint ink is caught by a full ink-bbox only some of
    the time, so its inclusion would vary the bbox height and rescale the digit
    differently each time (the same '9' landing 97k apart). Suit is already
    encoded by colour, so we keep only the TOP ink component -- the rows from the
    first inked row down to the gap before the suit mark -- giving the same face
    an identical normalization everywhere. Dragon/flower icons are a single block
    with no gap, so they pass through whole."""
    import cv2
    mask = _ink_mask(crop)
    rows = mask.sum(axis=1)
    inked = np.where(rows >= 2)[0]
    if len(inked) < 2:
        glyph = crop
    else:
        top = bottom = int(inked[0])
        for r in range(top, len(rows)):
            if rows[r] >= 2:
                bottom = r
            elif bottom - top >= 10:          # a real digit is >=~10px tall; stop at its gap
                break
        cols = np.where(mask[top:bottom + 1].sum(axis=0) >= 1)[0]
        glyph = crop[top:bottom + 1, cols[0]:cols[-1] + 1] if len(cols) else crop
    S = GLYPH_CANVAS
    h, w = glyph.shape[:2]
    sc = S / max(h, w)
    nh, nw = max(1, round(h * sc)), max(1, round(w * sc))
    g = cv2.resize(glyph, (nw, nh), interpolation=cv2.INTER_AREA)
    canvas = np.full((S, S, 3), 255, np.uint8)
    canvas[:nh, :nw] = g
    return canvas


def _crop_ratio_box(image: np.ndarray, gr: GameRect, box: tuple[float, float, float, float]) -> np.ndarray:
    x0, y0 = gr.ratio_to_image_px(box[0], box[1])
    x1, y1 = gr.ratio_to_image_px(box[2], box[3])
    h, w = image.shape[:2]
    x0, x1 = sorted((max(0, min(w, x0)), max(0, min(w, x1))))
    y0, y1 = sorted((max(0, min(h, y0)), max(0, min(h, y1))))
    return image[y0:y1, x0:x1]


def _sample_color(image: np.ndarray, gr: GameRect, rx: float, ry: float, k: int = 3) -> np.ndarray:
    px, py = gr.ratio_to_image_px(rx, ry)
    h, w = image.shape[:2]
    px = max(k, min(w - k - 1, px))
    py = max(k, min(h - k - 1, py))
    return image[py - k:py + k + 1, px - k:px + k + 1].reshape(-1, 3).mean(axis=0)


@dataclass
class Recognizer:
    labels: list[str] = field(default_factory=list)         # per-template label
    templates: list[np.ndarray] = field(default_factory=list)  # per-template canvas (uint8)
    felt_bgr: tuple[int, int, int] = (42, 66, 5)            # tableau background; calibrated
    felt_tol: float = 70.0                                  # color distance under which a slot reads empty
    min_ink: float = 0.035                                  # below this a glyph crop is blank (no card)
    knn: int = 1
    max_card_dist: float = 50000.0                          # column read stops above this (rejects phantom
                                                            # reads of a bottom card's central glyph)
    _stack: Optional[np.ndarray] = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        self._rebuild()

    def _rebuild(self):
        self._stack = (np.stack(self.templates).astype(np.int16) if self.templates else None)

    def add_sample(self, label: str, crop: np.ndarray) -> None:
        self.labels.append(label)
        self.templates.append(normalize_glyph(crop))
        self._stack = None

    def add_norm(self, label: str, norm: np.ndarray) -> None:
        self.labels.append(label)
        self.templates.append(norm)
        self._stack = None

    @property
    def distinct(self) -> set:
        return set(self.labels)

    # -- persistence ------------------------------------------------------
    @classmethod
    def load(cls, config_dir: str | Path) -> "Recognizer":
        config_dir = Path(config_dir)
        meta = json.loads((config_dir / "recognizer.json").read_text())
        with np.load(config_dir / "templates.npz") as z:
            templates = [z[k] for k in sorted(z.files, key=lambda s: int(s.split("_")[1]))]
        return cls(labels=meta["labels"], templates=templates,
                   felt_bgr=tuple(meta["felt_bgr"]), felt_tol=meta["felt_tol"],
                   min_ink=meta.get("min_ink", 0.035), knn=meta.get("knn", 1),
                   max_card_dist=meta.get("max_card_dist", 50000.0))

    def save(self, config_dir: str | Path) -> None:
        config_dir = Path(config_dir)
        config_dir.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(config_dir / "templates.npz",
                            **{f"t_{i}": t for i, t in enumerate(self.templates)})
        (config_dir / "recognizer.json").write_text(json.dumps(
            {"labels": self.labels, "felt_bgr": list(self.felt_bgr),
             "felt_tol": self.felt_tol, "min_ink": self.min_ink, "knn": self.knn,
             "max_card_dist": self.max_card_dist}, indent=2))

    # -- recognition ------------------------------------------------------
    def _scores(self, crop: np.ndarray):
        if self._stack is None:
            self._rebuild()
        norm = normalize_glyph(crop).astype(np.int16)
        return np.abs(self._stack - norm).sum(axis=(1, 2, 3))   # per-template SAD

    def classify_crop(self, crop: np.ndarray) -> Optional[str]:
        if not self.templates or ink_fraction(crop) < self.min_ink:
            return None
        d = self._scores(crop)          # _scores rebuilds the cache if invalidated
        idx = np.argsort(d)[: self.knn]
        votes = Counter(self.labels[i] for i in idx)
        # most votes; tie -> the label with the single nearest template
        return max(votes, key=lambda lab: (votes[lab], -min(d[i] for i in idx if self.labels[i] == lab)))

    def classify_scored(self, crop: np.ndarray):
        """(label, best_dist, margin) -- margin is best_dist of the runner-up
        label minus best_dist. Used to harvest only confident templates."""
        if not self.templates or ink_fraction(crop) < self.min_ink:
            return None, None, None
        d = self._scores(crop)
        order = np.argsort(d)
        best = self.labels[order[0]]
        runner = next((d[i] for i in order if self.labels[i] != best), None)
        return best, float(d[order[0]]), (None if runner is None else float(runner - d[order[0]]))

    def card_present(self, image, gr, layout, col, depth) -> bool:
        cx, cy = layout.card_grab_point(col, depth)
        color = _sample_color(image, gr, cx, cy)
        return float(np.linalg.norm(color - np.array(self.felt_bgr, float))) > self.felt_tol

    def read_card(self, image, gr, layout, col, depth) -> Optional[str]:
        return self.classify_crop(_crop_ratio_box(image, gr, layout.glyph_box(col, depth)))


def _column_card_count(image: np.ndarray, gr: GameRect, layout: Layout, col: int) -> int:
    """Number of cards in a tableau column, detected STRUCTURALLY from where the
    cream card-stack ends and the felt begins -- robust where per-glyph reads
    over-count (phantom hit on the bottom card's central glyph) or under-count.

    Samples a thin vertical strip near the card's right edge (cream, no glyphs)
    bounded above the bottom button bar, finds the lowest bright (card) row, and
    converts it to a count via the fan geometry."""
    rx = layout.col0_cx + col * layout.col_dx + 0.37 * layout.card_w
    px = gr.ratio_to_image_px(rx, 0.0)[0]
    y_top = gr.ratio_to_image_px(0.0, layout.row0_top - 0.5 * layout.card_dy)[1]
    # Stay above the NEW GAME/red strip bar. Tied to the calibrated button position
    # (0.912 - 0.052 == the original fixed 0.86) so a letterbox that ends at the felt
    # edge doesn't cut off long columns (an 8-card column used to read as 7).
    y_bot = gr.ratio_to_image_px(0.0, layout.new_game_cy - 0.052)[1]
    h, w = image.shape[:2]
    px = max(2, min(w - 3, px))
    strip = image[max(0, y_top):min(h, y_bot), px - 2:px + 3].mean(axis=(1, 2))
    bright = np.where(strip > 120)[0]
    if len(bright) == 0:
        return 0
    y_last_ratio = (gr.win_y + (y_top + int(bright.max())) / gr.scale - gr.game_y) / gr.game_h
    n = round((y_last_ratio - layout.card_h - layout.row0_top) / layout.card_dy) + 1
    return max(0, min(15, n))


def read_board(image: np.ndarray, gr: GameRect, layout: Layout, rec: Recognizer, max_depth: int = 16) -> GameState:
    """Parse a screenshot into a :class:`GameState`. Column LENGTHS come from the
    structural cream-stack detector (so the executor's grab/drop points match the
    real card counts); each card's face is then read at its glyph anchor. Locked
    free cells are inferred from the deck constraint (see below)."""
    columns: list[tuple[Card, ...]] = []
    for c in range(8):
        n = _column_card_count(image, gr, layout, c)
        col: list[Card] = []
        for d in range(min(n, max_depth)):
            crop = _crop_ratio_box(image, gr, layout.glyph_box(c, d))
            lab = rec.classify_crop(crop) or rec.classify_scored(crop)[0]
            if lab is None:
                break
            col.append(cards.parse_label(lab))
        columns.append(tuple(col))

    # Read each filled free cell, keeping its match distance (a locked dragon
    # stack renders as a checkered graphic, not a dragon glyph, so it matches
    # nothing -- a huge distance is itself the signal that the cell is locked).
    free_info: list = []           # (card_or_None, dist_or_None) per cell
    for i in range(3):
        if _cell_filled(image, gr, rec, *layout.free_center(i)):
            lab, dist, _ = rec.classify_scored(_crop_ratio_box(image, gr, layout.cell_glyph_box(*layout.free_center(i))))
            free_info.append((cards.parse_label(lab) if lab else None, dist))
        else:
            free_info.append((None, None))

    # Foundation ranks: trust the corner glyph when it matches a template
    # confidently (classify_crop returns None past its distance threshold), and
    # fall back to deck conservation only when it can't be read. Rationale: a
    # foundation renders its rank in the top-left corner, but as rank climbs the
    # large central suit graphic intrudes into that crop, so at 8-9 the match is
    # garbage and the old code left found=0 -- failing validation on near-won
    # boards and rerolling them (the "reset while winning" bug). Conservation
    # (each suit has 9 cards; the foundation holds the contiguous prefix 1..k, so
    # k = 9 - that suit's number cards still visible) fills exactly those
    # unreadable cells. We DON'T infer unconditionally because a confident glyph
    # read is independent of the tableau read, so it lets validate_deck still
    # catch a structural column miscount; blanket inference would silently shift
    # the foundation to absorb the miscount and let a corrupt board through.
    visible_num = [0, 0, 0]
    for col in columns:
        for cc in col:
            if cards.is_number(cc):
                visible_num[cards.suit_of(cc)] += 1
    for card, _dist in free_info:
        if card is not None and cards.is_number(card):
            visible_num[cards.suit_of(card)] += 1
    # Foundation ranks come from deck conservation only. classify_crop has no
    # distance cutoff, so a foundation glyph is always "confidently" read -- and
    # mid/high ranks misread (black 6 read as B4; a cleared board read as
    # found=(1,1,9), so real wins were reported as "stuck"). Column counts are
    # structural and reliable now, so conservation is the safer source.
    found = [max(0, 9 - visible_num[s]) for s in range(3)]

    flower = _cell_filled(image, gr, rec, *layout.flower_center())

    # LOCKED free cells from the deck constraint (no guessing which cell a dragon
    # button filled): a color with fewer than 4 dragons visible has the rest
    # collected into a free cell. Such a cell is either read as that dragon, or --
    # since the locked graphic matches no template -- as an unrecognized far match.
    dragon_seen = [0, 0, 0]
    for col in columns:
        for cc in col:
            if cards.is_dragon(cc):
                dragon_seen[cards.suit_of(cc)] += 1
    for card, dist in free_info:
        if card is not None and cards.is_dragon(card) and (dist is None or dist < _LOCK_DIST):
            dragon_seen[cards.suit_of(card)] += 1
    deficient = [x for x in range(3) if dragon_seen[x] < 4]

    # Two passes. A far match (>= _LOCK_DIST) is the checkered locked graphic, whatever
    # its nearest label says -- two locked cells both nearest to GD used to be read as
    # two GREEN stacks (G dragons 8, B dragons 0). So resolve close matches first, then
    # hand each far cell a distinct still-missing colour.
    free: list = [None, None, None]
    far: list = []
    for i, (card, dist) in enumerate(free_info):
        if card is None:
            continue
        if dist is not None and dist >= _LOCK_DIST:
            far.append(i)
        elif cards.is_dragon(card) and dragon_seen[cards.suit_of(card)] < 4:
            free[i] = locked(cards.suit_of(card))
            if cards.suit_of(card) in deficient:
                deficient.remove(cards.suit_of(card))
        else:
            free[i] = card
    for i in far:
        free[i] = locked(deficient.pop(0)) if deficient else free_info[i][0]

    return GameState(tuple(columns), tuple(free), (found[0], found[1], found[2]), flower)


def _cell_filled(image, gr, rec: Recognizer, cx: float, cy: float) -> bool:
    color = _sample_color(image, gr, cx, cy)
    return float(np.linalg.norm(color - np.array(rec.felt_bgr, float))) > rec.felt_tol
