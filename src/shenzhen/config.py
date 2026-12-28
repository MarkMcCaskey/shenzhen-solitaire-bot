"""Config loading: ``settings.yaml`` (behavior) and ``geometry.yaml`` (calibrated
window letterbox + board layout). Defaults are sensible so the pure-logic and
solver paths work with zero config; calibration fills in the IO specifics.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

from .geometry import Layout, WINDOW_OWNER_DEFAULT
from .moves import SupermoveRule, UNLIMITED, LIMITED

__all__ = ["Settings", "GeometryConfig", "repo_config_dir"]


def repo_config_dir() -> Path:
    # src/shenzhen/config.py -> repo root is two parents up from src/shenzhen
    return Path(__file__).resolve().parents[2] / "config"


@dataclass
class Settings:
    owner_substr: str = WINDOW_OWNER_DEFAULT
    target_wins: int = 100
    supermove: str = "unlimited"          # "unlimited" | "limited"  (calibrated)
    solve_time_s: float = 8.0
    # drag tuning (Quartz multi-segment)
    drag_segments: int = 9
    drag_down_ms: int = 24
    drag_seg_ms: int = 6
    drag_hold_ms: int = 38
    drag_up_ms: int = 26
    settle_ms: int = 350                  # (legacy) per-move settle; executor now scales adaptively
    deal_settle_ms: int = 700
    win_anim_ms: int = 3000               # wait out the victory animation before the next deal
    verify_every: int = 1                 # verify cadence (K); raised once proven
    max_resolves: int = 8
    screenshot_on_failure: bool = True

    @property
    def supermove_rule(self) -> SupermoveRule:
        return UNLIMITED if self.supermove == "unlimited" else LIMITED

    @classmethod
    def load(cls, config_dir: str | Path | None = None) -> "Settings":
        config_dir = Path(config_dir) if config_dir else repo_config_dir()
        path = config_dir / "settings.yaml"
        if not path.exists():
            return cls()
        import yaml
        data = yaml.safe_load(path.read_text()) or {}
        fields = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in fields})

    def save(self, config_dir: str | Path | None = None) -> None:
        config_dir = Path(config_dir) if config_dir else repo_config_dir()
        config_dir.mkdir(parents=True, exist_ok=True)
        import yaml
        (config_dir / "settings.yaml").write_text(yaml.safe_dump(asdict(self), sort_keys=False))


@dataclass
class GeometryConfig:
    """Calibrated mapping from a window to the board. ``letterbox`` are ratios of
    the game area within the window content rect; ``layout`` holds cell ratios."""
    letterbox: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    layout: Layout = field(default_factory=Layout)
    mouse_dy: float = 0.0

    @classmethod
    def load(cls, config_dir: str | Path | None = None) -> "GeometryConfig":
        config_dir = Path(config_dir) if config_dir else repo_config_dir()
        path = config_dir / "geometry.yaml"
        if not path.exists():
            return cls()
        import yaml
        data = yaml.safe_load(path.read_text()) or {}
        lb = tuple(data.get("letterbox", (0.0, 0.0, 1.0, 1.0)))
        layout = Layout.from_dict(data.get("layout", {}))
        return cls(letterbox=lb, layout=layout,   # type: ignore[arg-type]
                   mouse_dy=float(data.get("mouse_dy", 0.0)))

    def save(self, config_dir: str | Path | None = None) -> None:
        config_dir = Path(config_dir) if config_dir else repo_config_dir()
        config_dir.mkdir(parents=True, exist_ok=True)
        import yaml
        (config_dir / "geometry.yaml").write_text(
            yaml.safe_dump({"letterbox": list(self.letterbox), "layout": self.layout.to_dict(),
                            "mouse_dy": self.mouse_dy},
                           sort_keys=False))
