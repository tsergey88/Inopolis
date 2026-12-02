"""Единое оформление графиков для ноутбуков и отчета."""

from __future__ import annotations

import matplotlib.pyplot as plt

# Цвета рядов в фиксированном порядке. Цвет закреплен за сигналом, а не за
# его местом на графике, поэтому один сигнал везде одного цвета.
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300"]
SIGNAL_COLORS = {
    "pm": "#eb6834",
    "stator_winding": "#2a78d6",
    "stator_tooth": "#1baf7a",
    "stator_yoke": "#eda100",
    "coolant": "#e87ba4",
    "ambient": "#008300",
}
SIGNAL_LABELS = {
    "pm": "ротор (магниты)",
    "stator_winding": "статор, обмотка",
    "stator_tooth": "статор, зубец",
    "stator_yoke": "статор, ярмо",
    "coolant": "охлаждающая жидкость",
    "ambient": "воздух",
    "motor_speed": "обороты",
    "torque": "момент",
}
INK = "#0b0b0b"
MUTED = "#898781"
GRID = "#e1e0d9"
AXIS = "#c3c2b7"
SURFACE = "#fcfcfb"
# Последовательная шкала одного оттенка и расходящаяся шкала с серой серединой.
SEQUENTIAL = "Blues"
DIVERGING = "RdBu_r"


def setup_style() -> None:
    """Применяет оформление ко всем следующим графикам."""
    plt.rcParams.update(
        {
            "figure.facecolor": SURFACE,
            "axes.facecolor": SURFACE,
            "savefig.facecolor": SURFACE,
            "figure.dpi": 110,
            "axes.edgecolor": AXIS,
            "axes.labelcolor": INK,
            "axes.titlecolor": INK,
            "axes.titlesize": 11,
            "axes.titleweight": "normal",
            "axes.titlelocation": "left",
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "axes.axisbelow": True,
            "grid.color": GRID,
            "grid.linewidth": 0.6,
            "xtick.color": MUTED,
            "ytick.color": MUTED,
            "xtick.labelcolor": INK,
            "ytick.labelcolor": INK,
            "font.size": 10,
            "lines.linewidth": 1.6,
            "legend.frameon": False,
            "axes.prop_cycle": plt.cycler(color=SERIES),
        }
    )
