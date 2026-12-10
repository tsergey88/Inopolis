"""Эксперименты с алгоритмами: модели, подбор гиперпараметров, сравнение.

Все сравнения делаются перекрестной проверкой с группировкой по сессиям:
сессия целиком попадает либо в обучение, либо в проверку.
"""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np
import pandas as pd
from numpy.typing import ArrayLike
from scipy import stats
from sklearn.base import RegressorMixin, clone
from sklearn.compose import TransformedTargetRegressor
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.model_selection import GroupKFold, RandomizedSearchCV, cross_val_predict
from sklearn.neural_network import MLPRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from src.config import SEED
from src.features.build import ewma_batch, ewma_name

N_SPLITS = 5
# Для обучения берется каждый десятый отсчет сессии (шаг 5 с), см. thin.
THIN_EVERY = 10

MODEL_TITLES = {
    "ridge": "Линейная регрессия с регуляризацией",
    "rf": "Случайный лес",
    "hgb": "Градиентный бустинг",
    "mlp": "Нейронная сеть",
}


def thin(data: pd.DataFrame, every: int = THIN_EVERY) -> pd.DataFrame:
    """Оставляет каждую every-ю строку сессии.

    Соседние отсчеты отличаются на доли градуса и почти не добавляют
    информации, а время обучения растет пропорционально числу строк.
    Признаки при этом уже посчитаны на полной частоте.
    """
    return data[data["step"] % every == 0]


def build_model(name: str, **params: Any) -> RegressorMixin:
    """Создает модель по короткому имени с заданными гиперпараметрами."""
    if name == "linear":
        # Обычная линейная регрессия без регуляризации: базовая модель v0.
        return make_pipeline(StandardScaler(), LinearRegression(**params))
    if name == "ridge":
        return make_pipeline(StandardScaler(), Ridge(**params))
    if name == "rf":
        defaults = {"n_estimators": 100, "max_samples": 0.5, "n_jobs": 1, "random_state": SEED}
        return RandomForestRegressor(**{**defaults, **params})
    if name == "hgb":
        return HistGradientBoostingRegressor(**{"random_state": SEED, **params})
    if name == "mlp":
        defaults = {
            "max_iter": 200,
            "early_stopping": True,
            "n_iter_no_change": 10,
            "random_state": SEED,
        }
        network = make_pipeline(StandardScaler(), MLPRegressor(**{**defaults, **params}))
        # Нейросети удобнее учить на цели в единичном масштабе.
        return TransformedTargetRegressor(regressor=network, transformer=StandardScaler())
    raise ValueError(f"Неизвестная модель: {name}")


# Пространства поиска гиперпараметров. Имена соответствуют аргументам build_model.
PARAM_SPACES: dict[str, dict[str, Sequence[Any]]] = {
    "ridge": {"alpha": list(np.logspace(-3, 4, 15))},
    "rf": {
        "max_depth": [8, 12, 16, None],
        "min_samples_leaf": [5, 20, 50, 100],
        "max_features": [0.3, 0.5, 1.0],
    },
    "hgb": {
        "learning_rate": [0.03, 0.05, 0.1],
        "max_iter": [200, 400, 800],
        "max_leaf_nodes": [15, 31, 63],
        "min_samples_leaf": [20, 50, 200],
        "l2_regularization": [0.0, 0.1, 1.0],
    },
    "mlp": {
        "hidden_layer_sizes": [(32,), (64,), (64, 32), (128, 64)],
        "alpha": [1e-5, 1e-4, 1e-3, 1e-2],
        "learning_rate_init": [1e-3, 3e-3],
    },
}

# Число проверяемых сочетаний гиперпараметров.
N_ITER = {"ridge": 15, "rf": 8, "hgb": 12, "mlp": 8}


# Адрес гиперпараметра внутри составной модели. Префиксы повторяют имена шагов,
# которые make_pipeline дает по имени класса в нижнем регистре, и обертку
# TransformedTargetRegressor (regressor__). При изменении build_model их нужно поправить.
PARAM_PREFIXES = {
    "linear": "linearregression__",
    "ridge": "ridge__",
    "rf": "",
    "hgb": "",
    "mlp": "regressor__mlpregressor__",
}


def _search_params(name: str, space: dict[str, Sequence[Any]]) -> dict[str, Sequence[Any]]:
    """Переводит имена гиперпараметров в адреса внутри составной модели."""
    return {PARAM_PREFIXES[name] + key: list(values) for key, values in space.items()}


def tune(
    name: str,
    X: pd.DataFrame,
    y: pd.Series,
    groups: pd.Series,
    n_iter: int | None = None,
    n_splits: int = N_SPLITS,
    n_jobs: int = -1,
    space: dict[str, Sequence[Any]] | None = None,
) -> tuple[dict[str, Any], pd.DataFrame]:
    """Случайный поиск гиперпараметров с перекрестной проверкой по сессиям.

    Возвращает лучшие гиперпараметры и таблицу всех проверенных сочетаний.
    Критерий выбора: средняя абсолютная ошибка. Для модели без пространства
    поиска в PARAM_SPACES его нужно передать в space.
    """
    if space is None:
        if name not in PARAM_SPACES:
            raise ValueError(f"Для модели {name} нет пространства поиска: передайте space")
        space = PARAM_SPACES[name]
    grid = _search_params(name, space)
    total = int(np.prod([len(values) for values in grid.values()]))
    search = RandomizedSearchCV(
        build_model(name),
        grid,
        n_iter=min(n_iter or N_ITER.get(name, total), total),
        scoring="neg_mean_absolute_error",
        cv=GroupKFold(n_splits=n_splits),
        n_jobs=n_jobs,
        random_state=SEED,
        refit=False,
    )
    search.fit(X, y, groups=groups)

    table = pd.DataFrame(search.cv_results_)
    result = pd.DataFrame({key: table[f"param_{address}"] for key, address in zip(space, grid)})
    result["mae"] = -table["mean_test_score"]
    result["mae_std"] = table["std_test_score"]
    result["fit_time_s"] = table["mean_fit_time"]
    result = result.sort_values("mae").reset_index(drop=True)

    best = {key: result.loc[0, key] for key in space}
    best = {key: value.item() if hasattr(value, "item") else value for key, value in best.items()}
    return best, result


def oof_predictions(
    model: RegressorMixin,
    X: pd.DataFrame,
    y: pd.Series,
    groups: pd.Series,
    n_splits: int = N_SPLITS,
    n_jobs: int = -1,
) -> np.ndarray:
    """Прогнозы для каждой строки от модели, которая эту сессию не видела."""
    return cross_val_predict(
        clone(model), X, y, groups=groups, cv=GroupKFold(n_splits=n_splits), n_jobs=n_jobs
    )


def session_mae(profile_id: ArrayLike, y_true: ArrayLike, y_pred: ArrayLike) -> pd.Series:
    """Средняя абсолютная ошибка по каждой сессии."""
    frame = pd.DataFrame(
        {
            "profile_id": np.asarray(profile_id),
            "error": np.abs(np.asarray(y_pred, dtype=float) - np.asarray(y_true, dtype=float)),
        }
    )
    return frame.groupby("profile_id")["error"].mean()


def bootstrap_ci(
    values: Sequence[float], n_resamples: int = 10000, level: float = 0.95, seed: int = SEED
) -> tuple[float, float]:
    """Доверительный интервал среднего методом бутстрепа."""
    values = np.asarray(values, dtype=float)
    rng = np.random.default_rng(seed)
    samples = rng.choice(values, size=(n_resamples, len(values)), replace=True).mean(axis=1)
    tail = (1.0 - level) / 2.0 * 100.0
    low, high = np.percentile(samples, [tail, 100.0 - tail])
    return float(low), float(high)


def compare_paired(mae_a: pd.Series, mae_b: pd.Series) -> dict[str, float]:
    """Парное сравнение двух вариантов по ошибкам на одних и тех же сессиях.

    Проверяется, что вариант B точнее варианта A (односторонний критерий
    Уилкоксона). diff это среднее снижение ошибки при переходе от A к B:
    положительное значение означает, что B лучше.
    """
    mae_a, mae_b = mae_a.align(mae_b, join="inner")
    diff = (mae_a - mae_b).to_numpy()
    low, high = bootstrap_ci(diff)
    if np.allclose(diff, 0.0):
        p_value = 1.0
    else:
        p_value = float(stats.wilcoxon(mae_a, mae_b, alternative="greater").pvalue)
    return {
        "sessions": int(len(diff)),
        "mae_a": float(mae_a.mean()),
        "mae_b": float(mae_b.mean()),
        "diff": float(diff.mean()),
        "ci_low": low,
        "ci_high": high,
        "p_value": p_value,
        "b_better_share": float((diff > 0).mean()),
    }


def holm(p_values: Sequence[float]) -> list[float]:
    """Поправка Холма на множественные сравнения."""
    p_values = np.asarray(p_values, dtype=float)
    order = np.argsort(p_values)
    adjusted = np.empty(len(p_values))
    running = 0.0
    for rank, index in enumerate(order):
        running = max(running, (len(p_values) - rank) * p_values[index])
        adjusted[index] = min(1.0, running)
    return [float(value) for value in adjusted]


def add_ewma_columns(
    data: pd.DataFrame, signals: Sequence[str], time_constants: Sequence[float]
) -> pd.DataFrame:
    """Добавляет скользящие средние для дополнительных сигналов.

    Нужна для экспериментов с признаками, которых нет в слое features.
    Строки должны быть упорядочены по сессии и времени.
    """
    result = data.copy()
    names = [ewma_name(s, tau) for s in signals for tau in time_constants]
    block = np.empty((len(data), len(names)))
    position = 0
    for _, part in data.groupby("profile_id", sort=False):
        smoothed = ewma_batch(
            part[list(signals)].to_numpy(dtype=float),
            part["t_s"].to_numpy(dtype=float),
            time_constants,
        )
        block[position : position + len(part)] = smoothed.reshape(len(part), -1)
        position += len(part)
    result[names] = block
    return result
