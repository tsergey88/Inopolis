"""Показатели магнитов ротора по его температуре и свойствам класса магнитов."""

from __future__ import annotations

import numpy as np
from numpy.typing import ArrayLike

# Температура, при которой каталоги дают остаточную индукцию марок, °C.
REMANENCE_REFERENCE_C = 20.0


def magnet_indicators(
    rotor_c: ArrayLike, tmax_c: float, alpha_br_pct_per_c: float
) -> tuple[float, float] | tuple[np.ndarray, np.ndarray]:
    """Запас до предела магнитов, °C, и потеря остаточной индукции, %.

    Потеря считается относительно REMANENCE_REFERENCE_C по температурному
    коэффициенту индукции. Для одного числа возвращаются числа, для массива массивы.
    """
    rotor = np.asarray(rotor_c, dtype=float)
    margin = tmax_c - rotor
    loss = -alpha_br_pct_per_c * (rotor - REMANENCE_REFERENCE_C)
    if margin.ndim == 0:
        return float(margin), float(loss)
    return margin, loss
