"""Shared live-IO context: resolves the window, builds the coordinate mapping
and recognizer, and offers capture/read/click helpers used by both the executor
and the orchestrator.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np

from .capture import WindowInfo, find_game_window, grab_window_image
from .config import Settings, GeometryConfig
from .geometry import GameRect, Layout, detect_scale
from .io_mouse import Mouse, DragTuning, raise_app
from .recognize import Recognizer, read_board
from .state import GameState

__all__ = ["Session"]


@dataclass
class Session:
    window: WindowInfo
    gr: GameRect
    layout: Layout
    rec: Recognizer
    settings: Settings
    mouse: Mouse

    @classmethod
    def create(cls, settings: Settings, geom: GeometryConfig, rec: Recognizer | None = None) -> "Session":
        window = find_game_window(settings.owner_substr)
        scale = detect_scale(window.bounds)
        gr = GameRect.from_window(window.bounds, geom.letterbox, scale, geom.mouse_dy)
        if rec is None:
            from .config import repo_config_dir
            rec = Recognizer.load(repo_config_dir())
        mouse = Mouse(DragTuning(segments=settings.drag_segments, down_ms=settings.drag_down_ms,
                                 seg_ms=settings.drag_seg_ms, hold_ms=settings.drag_hold_ms,
                                 up_ms=settings.drag_up_ms))
        return cls(window, gr, geom.layout, rec, settings, mouse)

    # -- read -------------------------------------------------------------
    def image(self) -> np.ndarray:
        return grab_window_image(self.window.window_id)

    def read_state(self, image: np.ndarray | None = None) -> GameState:
        return read_board(image if image is not None else self.image(), self.gr, self.layout, self.rec)

    def felt_fast(self):
        """Fast downscaled snapshot of just the felt play area for cheap
        change/stability diffs. Uses a 1x window capture (a quarter the pixels)
        cropped to the felt interior by resolution-independent window fractions,
        excluding the animated circuit-editor backdrop. Recognition still uses the
        full-res Quartz capture (:meth:`image`)."""
        import cv2
        from .capture import grab_window_lowres
        img = grab_window_lowres(self.window.window_id)
        h, w = img.shape[:2]
        crop = img[int(0.16 * h):int(0.74 * h), int(0.21 * w):int(0.80 * w)]
        if crop.size == 0:
            crop = img
        return cv2.resize(crop, (160, 100)).astype(np.int16)

    def wait_until_stable(self, max_wait_s: float = 16.0, gap_ms: int = 50,
                          thresh: float = 0.8, need_stable: int = 5,
                          min_wait_s: float = 1.2) -> np.ndarray:
        """Return a full capture taken only once the felt has stopped changing.

        Polls the fast felt snapshot. The deal animation runs 5-10s in phases --
        cards deal in, then exposed aces/flower auto-slot to foundations -- so we
        require ``need_stable`` consecutive near-identical frames (and a min wait)
        to avoid settling during the brief pause between phases."""
        t0 = time.monotonic()
        prev = None
        stable = 0
        cur = self.felt_fast()
        while time.monotonic() - t0 < max_wait_s:
            if prev is not None and float(np.abs(cur - prev).mean()) < thresh:
                stable += 1
            else:
                stable = 0
            if stable >= need_stable and time.monotonic() - t0 >= min_wait_s:
                break
            prev = cur
            time.sleep(gap_ms / 1000.0)
            cur = self.felt_fast()
        return self.image()

    def read_state_stable(self, **kw) -> GameState:
        """Wait for the screen to settle (post-animation), then parse."""
        return self.read_state(self.wait_until_stable(**kw))

    def read_after_move(self, before_small, max_wait_s: float = 4.0, gap_ms: int = 40,
                        thresh: float = 0.8, change_thresh: float = 1.2,
                        need_stable: int = 2, min_wait_s: float = 0.05):
        """Read the board once the felt has CHANGED from ``before_small`` (a
        :meth:`felt_fast` snapshot taken before the move) AND settled.

        Returns ``(state, changed)``. Polls cheap felt snapshots for change- and
        stability-detection, parsing the board (the expensive step) only ONCE at
        the end -- so it returns as soon as a move's effect is visible and stable
        (fast for quiet moves, longer for auto-collect cascades) and never on the
        pre-animation board (the brief stable window before the card snaps), which
        would otherwise look like a failed move and trigger a needless re-drag."""
        t0 = time.monotonic()
        prev = None
        stable = 0
        cur = self.felt_fast()
        while time.monotonic() - t0 < max_wait_s:
            if prev is not None and float(np.abs(cur - prev).mean()) < thresh:
                stable += 1
            else:
                stable = 0
            changed = float(np.abs(cur - before_small).mean()) > change_thresh
            if stable >= need_stable and changed and time.monotonic() - t0 >= min_wait_s:
                return self.read_state(self.image()), True
            prev = cur
            time.sleep(gap_ms / 1000.0)
            cur = self.felt_fast()
        return self.read_state(self.image()), float(np.abs(cur - before_small).mean()) > change_thresh

    # -- write ------------------------------------------------------------
    def raise_window(self) -> None:
        raise_app(self.window.pid)

    def click_ratio(self, rx: float, ry: float) -> None:
        self.mouse.click(self.gr.ratio_to_mouse(rx, ry))
