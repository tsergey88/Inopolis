"""Обогащение: классы нагревостойкости изоляции с веб-страницы.

Источник: статья "Insulation system" в Википедии, таблица классов по
стандарту IEC 60085 (текст доступен по лицензии CC BY-SA).

Зачем это проекту: по предельной температуре класса считается признак
"запас до предела изоляции" для обмотки статора.

Запуск:
    python -m src.feature_store.scrape

Скрипт скачивает страницу, разбирает таблицу и сохраняет справочник
в PostgreSQL и в файл data/samples/insulation_classes.csv. Файл нужен, чтобы
конвейер работал и без доступа к сети.
"""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from src.config import PROJECT_ROOT

SOURCE_URL = "https://en.wikipedia.org/wiki/Insulation_system"
SNAPSHOT_PATH = PROJECT_ROOT / "data" / "samples" / "insulation_classes.csv"
COLUMNS = ["thermal_class", "letter", "max_hot_spot_c", "materials"]
USER_AGENT = "motor-virtual-sensor-course-project/1.0"


def fetch_page(url: str = SOURCE_URL, timeout: float = 20.0) -> str:
    """Скачивает страницу."""
    import requests

    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    response.raise_for_status()
    return response.text


def parse_insulation_classes(html: str) -> pd.DataFrame:
    """Достает из страницы таблицу классов нагревостойкости.

    Нужная таблица находится по заголовкам столбцов, а не по номеру, чтобы
    разбор не ломался при добавлении на страницу других таблиц.
    Строки без обозначения класса по IEC или без температуры пропускаются.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if not rows:
            continue
        header = [cell.get_text(" ", strip=True).lower() for cell in rows[0].find_all(["th", "td"])]
        try:
            class_index = next(i for i, text in enumerate(header) if text.startswith("iec 60085"))
            letter_index = next(i for i, text in enumerate(header) if text.startswith("old iec"))
            limit_index = next(i for i, text in enumerate(header) if "hot spot" in text)
        except StopIteration:
            continue
        materials_index = next((i for i, text in enumerate(header) if "materials" in text), None)

        records = []
        for row in rows[1:]:
            cells = [cell.get_text(" ", strip=True) for cell in row.find_all(["th", "td"])]
            if len(cells) <= max(class_index, letter_index, limit_index):
                continue
            class_match = re.fullmatch(r"\d+", cells[class_index])
            limit_match = re.search(r"(\d+(?:\.\d+)?)\s*°\s*C", cells[limit_index])
            if not class_match or not limit_match:
                continue
            materials = cells[materials_index] if materials_index is not None else ""
            records.append(
                {
                    "thermal_class": int(class_match.group()),
                    "letter": cells[letter_index] or None,
                    "max_hot_spot_c": float(limit_match.group(1)),
                    # Сноски вида [ 3 ] в тексте не нужны.
                    "materials": re.sub(r"\s*\[\s*\d+\s*\]", "", materials).strip() or None,
                }
            )
        if records:
            return pd.DataFrame(records, columns=COLUMNS).sort_values("thermal_class").reset_index(drop=True)
    raise ValueError("Таблица классов нагревостойкости на странице не найдена")


def save_snapshot(classes: pd.DataFrame, path: Path = SNAPSHOT_PATH) -> None:
    """Сохраняет справочник в файл."""
    path.parent.mkdir(parents=True, exist_ok=True)
    classes.to_csv(path, index=False)


def load_snapshot(path: Path = SNAPSHOT_PATH) -> pd.DataFrame:
    """Читает сохраненный справочник."""
    return pd.read_csv(path)


def save_classes(conn, classes: pd.DataFrame, source_url: str = SOURCE_URL) -> int:
    """Записывает справочник в PostgreSQL, заменяя прежние значения."""
    rows = [
        (
            int(row.thermal_class),
            None if pd.isna(row.letter) else str(row.letter),
            float(row.max_hot_spot_c),
            None if pd.isna(row.materials) else str(row.materials),
            source_url,
        )
        for row in classes.itertuples(index=False)
    ]
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO feature_store.insulation_classes
                (thermal_class, letter, max_hot_spot_c, materials, source_url)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (thermal_class) DO UPDATE SET
                letter = EXCLUDED.letter,
                max_hot_spot_c = EXCLUDED.max_hot_spot_c,
                materials = EXCLUDED.materials,
                source_url = EXCLUDED.source_url,
                scraped_at = now()
            """,
            rows,
        )
    conn.commit()
    return len(rows)


def scrape(conn=None, use_network: bool = True) -> pd.DataFrame:
    """Получает справочник: со страницы, а при недоступной сети из сохраненного файла."""
    classes = None
    if use_network:
        try:
            classes = parse_insulation_classes(fetch_page())
            save_snapshot(classes)
        except Exception as error:  # сеть недоступна или страница изменилась
            print(f"Страницу получить не удалось ({type(error).__name__}), используется сохраненный файл")
    if classes is None:
        classes = load_snapshot()
    if conn is not None:
        save_classes(conn, classes)
    return classes


def main() -> None:
    from src.config import SQL_DIR
    from src.db import connect, run_sql_file

    with connect() as conn:
        run_sql_file(conn, SQL_DIR / "feature_store.sql")
        classes = scrape(conn)
    print(classes[["thermal_class", "letter", "max_hot_spot_c"]].to_string(index=False))


if __name__ == "__main__":
    main()
