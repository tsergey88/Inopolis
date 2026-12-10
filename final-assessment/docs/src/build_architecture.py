"""Рисует архитектурную диаграмму в docs/architecture.png.

Запуск: python docs/src/build_architecture.py
"""

from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

OUT = Path(__file__).resolve().parents[1] / "architecture.png"

INK = "#0b0b0b"
MUTED = "#52514e"
# Цвет обозначает вид компонента.
KINDS = {
    "source": ("#f0efec", "#898781"),
    "process": ("#e3eefb", "#2a78d6"),
    "store": ("#e2f5ee", "#1baf7a"),
    "ml": ("#fdf1d6", "#c98500"),
    "serve": ("#fbe6dc", "#eb6834"),
}
LEGEND = [
    ("source", "источник данных"),
    ("process", "обработка"),
    ("store", "хранилище"),
    ("ml", "машинное обучение"),
    ("serve", "обслуживание и мониторинг"),
]

W, H = 2.95, 0.95
# Имя: (x центра, y центра, вид, заголовок, подпись)
NODES = {
    "csv": (1.7, 8.0, "source", "Датасет", "measures_v2.csv, 1,3 млн строк"),
    "web": (1.7, 6.5, "source", "Каталоги магнитов", "VAC, E-Magnets UK"),
    "sim": (1.7, 4.8, "source", "Имитатор автомобиля", "сигналы CAN, неисправности"),
    "etl": (5.2, 8.0, "process", "ETL-конвейер", "очистка, расчет признаков"),
    "scrape": (5.2, 6.5, "process", "Сбор и сверка", "PDF и HTML, два источника"),
    "kafka": (5.2, 4.8, "process", "Kafka", "тема telemetry, 3 раздела"),
    "consumer": (5.2, 3.0, "process", "Обработчик потока", "группа потребителей, ONNX"),
    "layers": (8.9, 8.0, "store", "Слои данных", "PostgreSQL: четыре слоя"),
    "fs": (8.9, 6.5, "store", "Хранилище признаков", "PostgreSQL: история, SQL-функции"),
    "redis": (8.9, 4.8, "store", "Redis", "состояние, последние признаки"),
    "log": (8.9, 3.0, "store", "Журнал прогнозов", "PostgreSQL: serving.predictions"),
    "train": (12.6, 8.0, "ml", "Обучение", "scikit-learn"),
    "eval": (12.6, 6.5, "ml", "Оценка моделей", "проверка по сессиям, гипотезы"),
    "models": (12.6, 5.0, "ml", "Модели ONNX", "карточка, контрольные примеры"),
    "api": (12.6, 3.0, "serve", "API", "FastAPI: REST и WebSocket"),
    "monitor": (12.6, 1.2, "serve", "Мониторинг", "качество по сессиям"),
    "ui": (16.2, 4.0, "serve", "Веб-интерфейс", "React, TypeScript, MUI"),
    "diag": (16.2, 2.0, "serve", "Диагностическое ПО", "API или ONNX локально"),
}

# Стрелки: (откуда, куда, сторона выхода, сторона входа)
EDGES = [
    ("csv", "etl", "r", "l"),
    ("etl", "layers", "r", "l"),
    ("layers", "train", "r", "l"),
    ("layers", "fs", "b", "t"),
    ("train", "eval", "b", "t"),
    ("eval", "models", "b", "t"),
    ("web", "scrape", "r", "l"),
    ("scrape", "fs", "r", "l"),
    ("fs", "redis", "b", "t"),
    ("sim", "kafka", "r", "l"),
    ("kafka", "consumer", "b", "t"),
    ("consumer", "log", "r", "l"),
    ("consumer", "redis", "r", "l"),
    ("models", "api", "b", "t"),
    ("redis", "api", "r", "l"),
    ("api", "ui", "r", "l"),
    ("api", "diag", "r", "l"),
    ("log", "monitor", "b", "l"),
]


def anchor(name: str, side: str) -> tuple[float, float]:
    x, y = NODES[name][0], NODES[name][1]
    return {
        "l": (x - W / 2, y),
        "r": (x + W / 2, y),
        "t": (x, y + H / 2),
        "b": (x, y - H / 2),
    }[side]


def main() -> None:
    fig, ax = plt.subplots(figsize=(18, 9.4), dpi=130)
    ax.set_xlim(0, 18.3)
    ax.set_ylim(0.2, 9.4)
    ax.axis("off")

    for name, (x, y, kind, title, subtitle) in NODES.items():
        fill, edge = KINDS[kind]
        ax.add_patch(
            FancyBboxPatch(
                (x - W / 2, y - H / 2), W, H,
                boxstyle="round,pad=0.02,rounding_size=0.12",
                facecolor=fill, edgecolor=edge, linewidth=1.3, zorder=2,
            )
        )
        ax.text(x, y + 0.16, title, ha="center", va="center", fontsize=11, color=INK, zorder=3)
        ax.text(x, y - 0.2, subtitle, ha="center", va="center", fontsize=8.5, color=MUTED, zorder=3)

    for source, target, out_side, in_side in EDGES:
        start, end = anchor(source, out_side), anchor(target, in_side)
        style = "arc3,rad=0"
        if (source, target) == ("log", "monitor"):
            style = "angle,angleA=90,angleB=0,rad=8"
        ax.add_patch(
            FancyArrowPatch(
                start, end, connectionstyle=style, arrowstyle="-|>", mutation_scale=13,
                linewidth=1.2, color=MUTED, zorder=1, shrinkA=2, shrinkB=2,
            )
        )

    # Обратная связь: мониторинг дает сигнал к переобучению (план). Линия идет в обход
    # остальных блоков по правому краю.
    right = 18.0
    start, end = anchor("monitor", "r"), anchor("train", "r")
    ax.plot([start[0], right, right], [start[1], start[1], end[1]], color=MUTED,
            linewidth=1.2, linestyle="--", zorder=1)
    ax.add_patch(
        FancyArrowPatch((right, end[1]), end, arrowstyle="-|>", mutation_scale=13,
                        linewidth=1.2, color=MUTED, linestyle="--", zorder=1, shrinkA=0, shrinkB=2)
    )
    ax.text(16.0, 8.22, "сигнал к переобучению", fontsize=9, color=MUTED, ha="center", va="bottom")

    for i, (kind, label) in enumerate(LEGEND):
        fill, edge = KINDS[kind]
        x = 0.5 + i * 3.3
        ax.add_patch(FancyBboxPatch((x, 0.33), 0.34, 0.22, boxstyle="round,pad=0.01,rounding_size=0.04",
                                    facecolor=fill, edgecolor=edge, linewidth=1.1))
        ax.text(x + 0.48, 0.44, label, fontsize=9.5, color=INK, va="center")

    fig.savefig(OUT, bbox_inches="tight", facecolor="white")
    print("Сохранено:", OUT.name)


if __name__ == "__main__":
    main()
