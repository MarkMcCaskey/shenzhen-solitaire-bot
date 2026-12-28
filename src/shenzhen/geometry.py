"""Coordinate model: the single place that reconciles the three coordinate
spaces. Get this wrong and every click lands off-target (the #1 macOS gotcha).

Three spaces:
  * **logical points** -- window bounds (Quartz) and mouse targets (pyautogui /
    Quartz events). 1x.
  * **physical pixels** -- what a screenshot contains. ``scale``x (2 on Retina).
  * **ratios** -- a cell's position as a fraction of the *game area*. Stored in
    ``geometry.yaml`` so anchors survive the window being moved or resized.

Everything board-related is authored as ratios. :class:`GameRect` turns a ratio
into either a mouse target (logical points) or a crop location in a
window-region screenshot (physical pixels).
"""
from __future__ import annotations

from dataclasses import dataclass, asdict, field

__all__ = ["GameRect", "Layout", "detect_scale", "WINDOW_OWNER_DEFAULT"]

WINDOW_OWNER_DEFAULT = "SHENZHEN"


@dataclass(frozen=True, slots=True)
class GameRect:
    """The letterboxed game area, resolved against a concrete window placement.

    ``win_*`` is the captured window region in logical points; ``game_*`` is the
    game area in logical points; ``scale`` converts logical -> screenshot pixels.
    """
    win_x: float
    win_y: float
    win_w: float
    win_h: float
    game_x: float
    game_y: float
    game_w: float
    game_h: float
    scale: float
    # The game's hit-test sits this many logical points below the drawn image
    # (measured on macOS: ~13). Applied to mouse targets only, never to captures.
    mouse_dy: float = 0.0

    @classmethod
    def from_window(cls, win_bounds, letterbox, scale: float, mouse_dy: float = 0.0) -> "GameRect":
        """Build from a window's logical bounds ``(x, y, w, h)`` and a letterbox
        expressed as ratios within the window ``(lx, ly, lw, lh)``."""
        wx, wy, ww, wh = win_bounds
        lx, ly, lw, lh = letterbox
        return cls(wx, wy, ww, wh,
                   wx + lx * ww, wy + ly * wh, lw * ww, lh * wh, scale, mouse_dy)

    # -- ratio (in game area) -> outputs ----------------------------------
    def ratio_to_mouse(self, rx: float, ry: float) -> tuple[float, float]:
        """Logical-point mouse target for a ratio within the game area."""
        return (self.game_x + rx * self.game_w, self.game_y + ry * self.game_h + self.mouse_dy)

    def ratio_to_image_px(self, rx: float, ry: float) -> tuple[int, int]:
        """Pixel in a screenshot of the *window region* (origin = window
        top-left), for a ratio within the game area."""
        lx = self.game_x + rx * self.game_w
        ly = self.game_y + ry * self.game_h
        return (round((lx - self.win_x) * self.scale),
                round((ly - self.win_y) * self.scale))

    def image_px_to_mouse(self, px: int, py: int) -> tuple[float, float]:
        """Inverse of a window-region screenshot pixel back to a mouse target."""
        return (self.win_x + px / self.scale, self.win_y + py / self.scale)

    @property
    def window_region(self) -> dict:
        """mss-style region (physical pixels) covering the whole window."""
        return {
            "left": round(self.win_x * self.scale),
            "top": round(self.win_y * self.scale),
            "width": round(self.win_w * self.scale),
            "height": round(self.win_h * self.scale),
        }


@dataclass(frozen=True, slots=True)
class Layout:
    """Parametric, corner-based board layout. All values are ratios within the
    game area (the felt). ``calibrate`` measures them from a real screenshot.

    Cards have a fixed size ``card_w x card_h``. A tableau card ``(col, depth)``
    has its TOP at ``row0_top + depth*card_dy`` and center-x ``col0_cx +
    col*col_dx`` (fanned: only the top ``card_dy`` strip of a buried card shows).
    The identifying glyph sits at every card's top-left corner -- the same offset
    works for fanned tableau cards and full cards in the top-row cells.
    """
    card_w: float = 0.0989
    card_h: float = 0.2528
    col0_cx: float = 0.0784
    col_dx: float = 0.1259
    row0_top: float = 0.3059
    card_dy: float = 0.0342
    # glyph crop: a box inset from a card's top-left corner
    glyph_inset_x: float = 0.012
    glyph_inset_y: float = 0.008
    glyph_w: float = 0.033
    glyph_h: float = 0.028
    # top-row cells (centers); cy shared
    toprow_cy: float = 0.1446
    free_cx: tuple[float, float, float] = (0.0784, 0.2043, 0.3302)
    found_cx: tuple[float, float, float] = (0.7079, 0.8338, 0.9597)
    flower_cx: float = 0.562
    dragon_cx: float = 0.4307
    dragon_cy: tuple[float, float, float] = (0.0539, 0.1442, 0.2345)
    # NEW GAME button -- below the felt, so its y-ratio exceeds 1 (extrapolated)
    new_game_cx: float = 0.86
    new_game_cy: float = 1.06

    # -- tableau ----------------------------------------------------------
    def card_top_left(self, col: int, depth: int) -> tuple[float, float]:
        return (self.col0_cx + col * self.col_dx - self.card_w / 2,
                self.row0_top + depth * self.card_dy)

    def card_grab_point(self, col: int, depth: int) -> tuple[float, float]:
        """Clickable point on a (possibly fanned) card: center of its visible
        top strip."""
        cx = self.col0_cx + col * self.col_dx
        return (cx, self.row0_top + depth * self.card_dy + self.card_dy / 2)

    def column_drop_point(self, col: int, ncards: int) -> tuple[float, float]:
        """Where to release a dragged run over a column (its current top card,
        or the empty-slot center)."""
        cx = self.col0_cx + col * self.col_dx
        depth = max(0, ncards - 1)
        return (cx, self.row0_top + depth * self.card_dy + self.card_h / 2)

    def glyph_box(self, col: int, depth: int) -> tuple[float, float, float, float]:
        x0, y0 = self.card_top_left(col, depth)
        x0 += self.glyph_inset_x
        y0 += self.glyph_inset_y
        return (x0, y0, x0 + self.glyph_w, y0 + self.glyph_h)

    # -- cells ------------------------------------------------------------
    def cell_glyph_box(self, cx: float, cy: float) -> tuple[float, float, float, float]:
        x0 = cx - self.card_w / 2 + self.glyph_inset_x
        y0 = cy - self.card_h / 2 + self.glyph_inset_y
        return (x0, y0, x0 + self.glyph_w, y0 + self.glyph_h)

    def free_center(self, i: int) -> tuple[float, float]:
        return (self.free_cx[i], self.toprow_cy)

    def found_center(self, i: int) -> tuple[float, float]:
        return (self.found_cx[i], self.toprow_cy)

    def flower_center(self) -> tuple[float, float]:
        return (self.flower_cx, self.toprow_cy)

    def dragon_button(self, i: int) -> tuple[float, float]:
        return (self.dragon_cx, self.dragon_cy[i])

    def new_game(self) -> tuple[float, float]:
        return (self.new_game_cx, self.new_game_cy)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Layout":
        fields = {f for f in cls.__dataclass_fields__}
        return cls(**{k: (tuple(v) if isinstance(v, list) else v)
                      for k, v in d.items() if k in fields})


def detect_scale(window_bounds=None) -> float:
    """Physical pixels per logical point for the display showing the window.

    Tries the window's display backing-scale via AppKit; falls back to the
    main-screen scale, then to 1.0. Imported lazily so the pure conversion math
    above stays headless-testable.
    """
    try:
        from AppKit import NSScreen
        screens = NSScreen.screens()
        if window_bounds is not None and screens:
            wx, wy, ww, wh = window_bounds
            cx, cy = wx + ww / 2, wy + wh / 2
            for s in screens:
                fr = s.frame()
                ox, oy, sw, sh = fr.origin.x, fr.origin.y, fr.size.width, fr.size.height
                if ox <= cx <= ox + sw and oy <= cy <= oy + sh:
                    return float(s.backingScaleFactor())
        main = NSScreen.mainScreen()
        if main is not None:
            return float(main.backingScaleFactor())
    except Exception:
        pass
    return 1.0
