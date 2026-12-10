"""Обогащение: свойства марок неодимовых магнитов из каталогов производителей.

Зачем это проекту. Температура ротора важна из-за магнитов: при нагреве они
теряют индукцию, а выше предельной рабочей температуры размагничиваются
необратимо. Каталоги производителей дают для каждой марки две нужные величины:
    - предельную рабочую температуру;
    - температурный коэффициент остаточной индукции (на сколько процентов
      слабеет магнит при нагреве на 1 °C).
По ним считаются показатели для диагноста: запас до предела магнитов и потеря
индукции при текущей температуре ротора.

Источники: два независимых производителя, данные сверяются между собой.
    VAC (Германия): брошюра VACODYM/VACOMAX PD002, таблица 1, PDF. Копия
        документа производителя на сервере ЦЕРН (indico.cern.ch).
    E-Magnets UK (Великобритания): веб-страница о температурных классах
        неодимовых магнитов, HTML-таблица.
Справочные данные ни одного из источников не являются данными о магнитах
стендового двигателя: марка его магнитов неизвестна и выбирается по допущению.

Модуль вызывается из полного обновления хранилища признаков:
    python -m src.feature_store.materialize
Там каталоги скачиваются, разбираются и сверяются, результат сохраняется
в PostgreSQL и в файл data/samples/magnet_grades.csv, выбирается класс магнитов
и пересчитывается история признаков. Файл нужен, чтобы конвейер работал без
доступа к сети. Отдельного запуска у модуля нет: иначе таблицы каталогов,
выбранный класс и история признаков могли бы разойтись.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import numpy as np
import pandas as pd

from src.config import PROJECT_ROOT

SOURCES = {
    "VAC": "https://indico.cern.ch/event/682107/attachments/1560598/2465492/VACODYM-VACOMAX-PD002_2015_en.pdf",
    "E-Magnets UK": "https://e-magnetsuk.com/introduction-to-neodymium-magnets/temperature-ratings/",
}
SNAPSHOT_PATH = PROJECT_ROOT / "data" / "samples" / "magnet_grades.csv"
# Выбранный класс магнитов: его читает сервис, чтобы считать показатели по оценке ротора.
SELECTED_PATH = PROJECT_ROOT / "data" / "samples" / "magnet_series.json"
USER_AGENT = "motor-virtual-sensor-course-project/1.0"
COLUMNS = ["source", "grade", "br_t", "hcj_ka_m", "alpha_br_pct_per_c", "tmax_c"]

# Температурные классы марок по общепринятой схеме обозначений: буква после
# числа в названии марки задает предельную рабочую температуру.
SERIES = (
    ("N", 80.0),
    ("M", 100.0),
    ("H", 120.0),
    ("SH", 150.0),
    ("UH", 180.0),
    ("EH", 200.0),
    ("AH", 230.0),
)
SERIES_ORDER = [name for name, _ in SERIES]

# Допустимые расхождения между источниками для одного класса.
ALPHA_TOLERANCE = 0.02   # %/°C
TMAX_TOLERANCE = 15.0    # °C


def fetch_page(url: str, timeout: float = 60.0) -> str:
    """Скачивает веб-страницу."""
    import requests

    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    response.raise_for_status()
    return response.text


def fetch_pdf(url: str, timeout: float = 120.0) -> bytes:
    """Скачивает документ."""
    import requests

    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    response.raise_for_status()
    if not response.content.startswith(b"%PDF"):
        raise ValueError(f"По адресу {url} не PDF")
    return response.content


def pdf_text(content: bytes) -> str:
    """Текст всех страниц PDF."""
    import pdfplumber

    with pdfplumber.open(io.BytesIO(content)) as pdf:
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


_NUMBER = r"-?\d+(?:\.\d+)?"


def parse_vac(text: str) -> pd.DataFrame:
    """Разбирает таблицу 1 брошюры VAC: свойства марок VACODYM при 20 °C.

    Строка таблицы: название, код, страница, затем числа по порядку:
    Br тип. (Тл, кГс), Br мин. (Тл, кГс), HcB тип. (кА/м, кЭ), HcB мин. (кА/м, кЭ),
    HcJ мин. (кА/м, кЭ), (BH)max тип. и мин. (кДж/м3, МГсЭ), температурные
    коэффициенты Br и HcJ для 20-100 °C и, не для всех марок, для 20-150 °C,
    плотность, предельная температура (°C, °F).
    """
    rows, skipped = [], []
    pattern = re.compile(rf"VACODYM (\d{{3}} [A-Z]{{2}})\s+\d+/[\d.]+\s+\d+\s+((?:{_NUMBER}\s*)+)")
    for match in pattern.finditer(text):
        numbers = [float(value) for value in match.group(2).split()]
        if len(numbers) not in (19, 21):
            skipped.append(match.group(1))
            continue
        rows.append(
            {
                "source": "VAC",
                "grade": f"VACODYM {match.group(1)}",
                "br_t": numbers[0],
                "hcj_ka_m": numbers[8],
                "alpha_br_pct_per_c": numbers[14],
                "tmax_c": numbers[-2],
            }
        )
    if skipped:
        print(f"VAC: строки не разобраны, число значений не совпало: {', '.join(skipped)}")
    frame = pd.DataFrame(rows, columns=COLUMNS).drop_duplicates("grade")
    if frame.empty:
        raise ValueError("Таблица марок VAC не найдена")
    return frame.reset_index(drop=True)


def parse_emagnets(html: str) -> pd.DataFrame:
    """Разбирает таблицу температурных классов со страницы E-Magnets UK.

    Таблица находится по заголовку "MAGNET TYPE SUFFIX". Строка: буквенный
    суффикс класса (пустой суффикс означает класс N), коэффициенты индукции
    и коэрцитивной силы, предельная рабочая температура в виде "120ºC = 248 ºF".
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for table in soup.find_all("table"):
        if "MAGNET TYPE SUFFIX" not in table.get_text(" ", strip=True).upper():
            continue
        for tr in table.find_all("tr"):
            cells = [cell.get_text(" ", strip=True) for cell in tr.find_all(["th", "td"])]
            if len(cells) < 4:
                continue
            suffix = cells[0].replace(" ", "").upper()
            alpha_match = re.fullmatch(r"-0?\.\d+", cells[1].replace(",", "."))
            tmax_match = re.match(r"(\d{2,3})\s*[º°]", cells[3])
            if alpha_match is None or tmax_match is None:
                continue
            # "VH / AH" это два обозначения одного класса.
            series = "AH" if "AH" in suffix else (suffix or "N")
            if series not in SERIES_ORDER:
                continue
            rows.append(
                {
                    "source": "E-Magnets UK",
                    "grade": series,
                    "br_t": np.nan,
                    "hcj_ka_m": np.nan,
                    "alpha_br_pct_per_c": float(alpha_match.group()),
                    "tmax_c": float(tmax_match.group(1)),
                }
            )
    frame = pd.DataFrame(rows, columns=COLUMNS).drop_duplicates("grade")
    if frame.empty:
        raise ValueError("Таблица температурных классов E-Magnets UK не найдена")
    return frame.reset_index(drop=True)


def series_of(tmax_c: float) -> str:
    """Температурный класс марки по ее предельной температуре.

    Берется старший класс, номинальный предел которого не выше предела марки
    с допуском 5 °C (марка с пределом 115 °C относится к классу H на 120 °C).
    Марки с пределом ниже 75 °C относятся к классу N: поэтому сводный предел
    класса N получается ниже номинальных 80 °C.
    """
    name = SERIES[0][0]
    for series, limit in SERIES:
        if tmax_c >= limit - 5.0:
            name = series
    return name


def consensus(grades: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Сверяет источники и сводит их в таблицу по температурным классам.

    Возвращает две таблицы:
    - сводку по классам: предельная температура берется наименьшая из источников
      (осторожная оценка), коэффициент индукции средний;
    - расхождения: классы, по которым источники расходятся сильнее допуска.
    """
    data = grades.assign(series=grades["tmax_c"].map(series_of))
    per_source = data.groupby(["series", "source"]).agg(
        tmax_c=("tmax_c", "median"), alpha_br_pct_per_c=("alpha_br_pct_per_c", "median"),
        grades=("grade", "count"),
    ).reset_index()

    rows, conflicts = [], []
    for series, part in per_source.groupby("series"):
        row = {
            "series": series,
            "nominal_tmax_c": dict(SERIES)[series],
            "tmax_c": float(part["tmax_c"].min()),
            "alpha_br_pct_per_c": float(part["alpha_br_pct_per_c"].mean()),
            "sources": int(part["source"].nunique()),
            "grades": int(part["grades"].sum()),
        }
        rows.append(row)
        if row["sources"] > 1:
            alpha_gap = float(part["alpha_br_pct_per_c"].max() - part["alpha_br_pct_per_c"].min())
            tmax_gap = float(part["tmax_c"].max() - part["tmax_c"].min())
            if alpha_gap > ALPHA_TOLERANCE or tmax_gap > TMAX_TOLERANCE:
                conflicts.append({"series": series, "alpha_gap": alpha_gap, "tmax_gap": tmax_gap})

    summary = pd.DataFrame(rows)
    summary["order"] = summary["series"].map(SERIES_ORDER.index)
    summary = summary.sort_values("order").drop(columns="order").reset_index(drop=True)
    return summary, pd.DataFrame(conflicts, columns=["series", "alpha_gap", "tmax_gap"])


def select_series(summary: pd.DataFrame, observed_max_c: float) -> pd.Series:
    """Выбирает класс магнитов по допущению.

    Марка магнитов стендового двигателя неизвестна. Берется наименьший класс,
    подтвержденный двумя источниками, предельная температура которого выше
    наибольшей температуры ротора в данных: магниты более низкого класса такой
    нагрев бы не выдержали.
    """
    confirmed = summary[(summary["sources"] > 1) & (summary["tmax_c"] > observed_max_c)]
    if confirmed.empty:
        raise ValueError("Нет класса магнитов, подтвержденного двумя источниками")
    return confirmed.iloc[0]


def save_selected(series: pd.Series, observed_max_c: float, path: Path | None = None) -> dict:
    """Сохраняет выбранный класс магнитов для сервиса."""
    import json

    path = path or SELECTED_PATH
    data = {
        "series": str(series["series"]),
        "tmax_c": float(series["tmax_c"]),
        "alpha_br_pct_per_c": round(float(series["alpha_br_pct_per_c"]), 4),
        "sources": int(series["sources"]),
        "assumption": (
            "Марка магнитов стендового двигателя неизвестна. Выбран наименьший класс, "
            "подтвержденный двумя каталогами, предел которого выше наибольшей температуры "
            f"ротора в данных ({observed_max_c:.1f} °C)."
        ),
        "source_urls": list(SOURCES.values()),
    }
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return data


def magnet_indicators(rotor_c, tmax_c: float, alpha_br_pct_per_c: float):
    """Запас до предела магнитов и потеря остаточной индукции относительно 20 °C, %.

    Работает и с одним числом, и с массивом.
    """
    rotor = np.asarray(rotor_c, dtype=float)
    margin = tmax_c - rotor
    loss = -alpha_br_pct_per_c * (rotor - 20.0)
    if margin.ndim == 0:
        return float(margin), float(loss)
    return margin, loss


def collect(use_network: bool = True) -> pd.DataFrame:
    """Строки обоих каталогов: из сети, а при недоступной сети из сохраненного файла."""
    if use_network:
        try:
            frames = [
                parse_vac(pdf_text(fetch_pdf(SOURCES["VAC"]))),
                parse_emagnets(fetch_page(SOURCES["E-Magnets UK"])),
            ]
            grades = pd.concat(frames, ignore_index=True)
            save_snapshot(grades)
            return grades
        except ImportError:
            # Нет библиотеки разбора: это ошибка установки, а не сети, ее нельзя скрывать.
            raise
        except Exception as error:  # сеть недоступна или документ изменился
            print(f"Каталоги получить не удалось ({type(error).__name__}: {error}), используется сохраненный файл")
    return load_snapshot()


def save_snapshot(grades: pd.DataFrame, path: Path | None = None) -> None:
    path = path or SNAPSHOT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    grades.to_csv(path, index=False)


def load_snapshot(path: Path | None = None) -> pd.DataFrame:
    return pd.read_csv(path or SNAPSHOT_PATH)


def save_to_db(conn, grades: pd.DataFrame, summary: pd.DataFrame) -> None:
    """Записывает строки каталогов и сводку по классам в PostgreSQL."""
    def clean(value):
        return None if pd.isna(value) else value

    with conn.cursor() as cur:
        cur.execute("TRUNCATE feature_store.magnet_grades, feature_store.magnet_series")
        cur.executemany(
            "INSERT INTO feature_store.magnet_grades "
            "(source, source_url, grade, br_t, hcj_ka_m, alpha_br_pct_per_c, tmax_c) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [
                (row.source, SOURCES.get(row.source, ""), row.grade, clean(row.br_t),
                 clean(row.hcj_ka_m), row.alpha_br_pct_per_c, row.tmax_c)
                for row in grades.itertuples(index=False)
            ],
        )
        cur.executemany(
            "INSERT INTO feature_store.magnet_series "
            "(series, nominal_tmax_c, tmax_c, alpha_br_pct_per_c, sources, grades) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [
                (row.series, row.nominal_tmax_c, row.tmax_c, row.alpha_br_pct_per_c,
                 int(row.sources), int(row.grades))
                for row in summary.itertuples(index=False)
            ],
        )
    conn.commit()
