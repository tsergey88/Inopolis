"""Тесты хранилища признаков без внешних сервисов."""

import json

import pandas as pd
import pytest

from src.config import PROJECT_ROOT
from src.feature_store import magnets
from src.feature_store.offline import FEATURE_NAMES, FEATURES, _check_names, entity_id
from src.feature_store.online import KEY_PREFIX, OnlineFeatureStore, materialize
from src.features.build import feature_names

FIXTURES = PROJECT_ROOT / "tests" / "fixtures"


# Каталоги магнитов

VAC_TEXT = (FIXTURES / "vac_table_excerpt.txt").read_text(encoding="utf-8")
EMAGNETS_HTML = (FIXTURES / "emagnets_temperature_ratings_excerpt.html").read_text(encoding="utf-8")


def test_parse_vac_table():
    grades = magnets.parse_vac(VAC_TEXT).set_index("grade")

    assert len(grades) == 7
    row = grades.loc["VACODYM 238 TP"]
    assert row["br_t"] == 1.37
    assert row["hcj_ka_m"] == 1273
    assert row["alpha_br_pct_per_c"] == -0.111
    assert row["tmax_c"] == 120
    # У марки 510 HR нет коэффициентов для 20-150 °C: строка короче, но разбирается.
    assert grades.loc["VACODYM 510 HR", "tmax_c"] == 60
    assert grades.loc["VACODYM 510 HR", "alpha_br_pct_per_c"] == -0.115


def test_parse_vac_without_table():
    with pytest.raises(ValueError, match="VAC не найдена"):
        magnets.parse_vac("Brochure text without the table")


def test_parse_emagnets_table():
    series = magnets.parse_emagnets(EMAGNETS_HTML).set_index("grade")

    assert list(series.index) == ["N", "M", "H", "SH", "UH", "EH", "AH"]
    assert series.loc["N", "tmax_c"] == 80
    assert series.loc["H", "alpha_br_pct_per_c"] == -0.11
    assert series.loc["AH", "tmax_c"] == 230


def test_parse_emagnets_without_table():
    with pytest.raises(ValueError, match="E-Magnets UK не найдена"):
        magnets.parse_emagnets("<table><tr><td>A</td><td>B</td><td>C</td><td>D</td></tr></table>")


@pytest.mark.parametrize(
    "tmax, expected",
    [(50, "N"), (80, "N"), (100, "M"), (110, "M"), (120, "H"), (140, "H"), (150, "SH"), (190, "UH"), (230, "AH")],
)
def test_series_of(tmax, expected):
    assert magnets.series_of(tmax) == expected


def both_sources():
    return pd.concat([magnets.parse_vac(VAC_TEXT), magnets.parse_emagnets(EMAGNETS_HTML)], ignore_index=True)


def test_consensus_takes_conservative_limit_and_counts_sources():
    summary, conflicts = magnets.consensus(both_sources())
    by_series = summary.set_index("series")

    assert by_series.loc["H", "sources"] == 2
    # Для класса H VAC дает 120 и 140 °C (медиана 130), E-Magnets UK дает 120 °C.
    assert by_series.loc["H", "tmax_c"] == 120
    assert by_series.loc["EH", "sources"] == 1    # в фрагменте VAC нет марок класса EH
    # Во фрагменте по одной марке на класс, поэтому по классам N и M медиана не
    # сглаживает различия и источники расходятся. По полному каталогу расхождений нет.
    assert set(conflicts["series"]) == {"N", "M"}
    assert list(summary["series"]) == [s for s in magnets.SERIES_ORDER if s in set(summary["series"])]


def test_consensus_reports_disagreement():
    grades = both_sources()
    grades.loc[grades["grade"] == "SH", "alpha_br_pct_per_c"] = -0.2

    _, conflicts = magnets.consensus(grades)

    assert "SH" in set(conflicts["series"])


def test_select_series_needs_two_sources_and_enough_margin():
    summary, _ = magnets.consensus(both_sources())

    assert magnets.select_series(summary, 113.6)["series"] == "H"
    assert magnets.select_series(summary, 130.0)["series"] == "SH"
    with pytest.raises(ValueError):
        magnets.select_series(summary, 500.0)


def test_magnet_indicators():
    margin, loss = magnets.magnet_indicators(100.0, 120.0, -0.11)

    assert margin == pytest.approx(20.0)
    assert loss == pytest.approx(8.8)
    margins, losses = magnets.magnet_indicators([20.0, 120.0], 120.0, -0.11)
    assert list(margins) == [100.0, 0.0]
    assert losses[0] == pytest.approx(0.0)


def test_collect_falls_back_to_snapshot(monkeypatch, capsys, tmp_path):
    def no_network(*args, **kwargs):
        raise ConnectionError("нет сети")

    snapshot = tmp_path / "grades.csv"
    magnets.save_snapshot(both_sources(), snapshot)
    monkeypatch.setattr(magnets, "fetch_pdf", no_network)
    monkeypatch.setattr(magnets, "SNAPSHOT_PATH", snapshot)

    grades = magnets.collect(use_network=True)

    assert set(grades["source"]) == {"VAC", "E-Magnets UK"}
    assert "используется сохраненный файл" in capsys.readouterr().out


def test_collect_does_not_hide_missing_library(monkeypatch):
    def no_library(content):
        raise ImportError("pdfplumber")

    monkeypatch.setattr(magnets, "fetch_pdf", lambda url: b"%PDF")
    monkeypatch.setattr(magnets, "pdf_text", no_library)

    with pytest.raises(ImportError):
        magnets.collect()


def test_parse_vac_reports_skipped_rows(capsys):
    broken = VAC_TEXT.replace("7.6 120 250", "7.6 120 250 12")

    grades = magnets.parse_vac(broken)

    assert "VACODYM 238 TP" not in set(grades["grade"])
    assert "238 TP" in capsys.readouterr().out


def test_collect_uses_both_sources(monkeypatch):
    monkeypatch.setattr(magnets, "fetch_pdf", lambda url: b"%PDF")
    monkeypatch.setattr(magnets, "pdf_text", lambda content: VAC_TEXT)
    monkeypatch.setattr(magnets, "fetch_page", lambda url: EMAGNETS_HTML)
    saved = {}
    monkeypatch.setattr(magnets, "save_snapshot", lambda grades, path=None: saved.update(n=len(grades)))

    grades = magnets.collect()

    assert saved["n"] == len(grades) == 14


def test_repository_snapshots_are_usable():
    grades = magnets.load_snapshot()
    summary, conflicts = magnets.consensus(grades)

    # По полным каталогам источники сходятся по всем классам.
    assert conflicts.empty
    assert (summary["sources"] == 2).all()
    selected = json.loads(magnets.SELECTED_PATH.read_text(encoding="utf-8"))

    assert set(grades["source"]) == {"VAC", "E-Magnets UK"}
    row = summary.set_index("series").loc[selected["series"]]
    assert selected["sources"] == row["sources"] == 2
    assert selected["tmax_c"] == row["tmax_c"]
    assert selected["alpha_br_pct_per_c"] == pytest.approx(row["alpha_br_pct_per_c"])


class RecordingConnection:
    """Запоминает строки, переданные в базу."""

    def __init__(self):
        self.rows, self.commits, self.batches = [], 0, []

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        pass

    def executemany(self, sql, rows):
        self.rows = list(rows)
        self.batches.append(self.rows)

    def commit(self):
        self.commits += 1


def test_save_to_db_writes_grades_and_series():
    summary, _ = magnets.consensus(both_sources())
    conn = RecordingConnection()

    magnets.save_to_db(conn, both_sources(), summary)

    assert conn.commits == 1
    assert len(conn.batches) == 2
    grades_rows, series_rows = conn.batches
    assert len(grades_rows) == 14
    assert grades_rows[-1][3] is None            # у E-Magnets UK нет индукции марки
    assert grades_rows[0][1] == magnets.SOURCES["VAC"]
    assert len(series_rows) == len(summary)


def test_save_selected(tmp_path):
    summary, _ = magnets.consensus(both_sources())
    path = tmp_path / "selected.json"

    data = magnets.save_selected(magnets.select_series(summary, 113.6), 113.6, path)

    assert json.loads(path.read_text(encoding="utf-8")) == data
    assert data["series"] == "H" and "113.6" in data["assumption"]


# Реестр признаков


def test_registry_has_at_least_five_model_features():
    used = [name for name, _, _, _, used_by_model in FEATURES if used_by_model]

    assert len(used) >= 5
    assert set(used) <= set(feature_names())
    assert len(FEATURE_NAMES) == len(set(FEATURE_NAMES))


def test_check_names_and_entity_id():
    assert _check_names(None) == list(FEATURE_NAMES)
    assert _check_names(["coolant"]) == ["coolant"]
    with pytest.raises(KeyError, match="Неизвестные признаки"):
        _check_names(["coolant; DROP TABLE x"])
    assert entity_id(70) == "session-70"


# Оперативное хранилище


class FakeRedis:
    def __init__(self):
        self.hashes, self.ttl = {}, {}

    def delete(self, key):
        self.hashes.pop(key, None)

    def hset(self, key, mapping):
        self.hashes.setdefault(key, {}).update(mapping)

    def expire(self, key, ttl):
        self.ttl[key] = ttl

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def keys(self, pattern):
        prefix = pattern.rstrip("*")
        return [key for key in self.hashes if key.startswith(prefix)]


@pytest.fixture
def online_store(monkeypatch):
    """Оперативное хранилище, заполненное двумя сущностями."""
    rows = []
    for entity, base in (("session-1", 10.0), ("session-2", 20.0)):
        row = {name: base + i for i, name in enumerate(FEATURE_NAMES)}
        row.update(entity_id=entity, event_time_s=base * 100)
        rows.append(row)
    rows[1]["winding_margin_c"] = float("nan")     # справочник не загружен: запаса нет
    monkeypatch.setattr("src.feature_store.online.read_frame", lambda conn, query: pd.DataFrame(rows))
    client = FakeRedis()
    written = materialize(conn=None, client=client, ttl_s=60)
    return OnlineFeatureStore(client), client, written


def test_materialize_writes_latest_values(online_store):
    store, client, written = online_store

    assert written == 2
    assert client.ttl[KEY_PREFIX + "session-1"] == 60
    assert store.list_entities() == ["session-1", "session-2"]


def test_get_features_all_and_selected(online_store):
    store, _, _ = online_store

    everything = store.get_features("session-1")
    selected = store.get_features("session-1", ["coolant", "ambient"])

    assert set(everything) == set(FEATURE_NAMES) | {"event_time_s"}
    assert everything["coolant"] == 10.0
    assert selected == {"coolant": 10.0, "ambient": 11.0, "event_time_s": 1000.0}


def test_get_features_missing_value_and_entity(online_store):
    store, _, _ = online_store

    assert "winding_margin_c" not in store.get_features("session-2")
    assert store.get_features("session-404") is None
    with pytest.raises(KeyError):
        store.get_features("session-1", ["no_such_feature"])


def test_get_many(online_store):
    store, _, _ = online_store

    result = store.get_many(["session-2", "session-404"], ["coolant"])

    assert result["session-2"]["coolant"] == 20.0
    assert result["session-404"] is None


def test_materialize_replaces_old_values(online_store, monkeypatch):
    store, client, _ = online_store
    row = {name: 1.0 for name in FEATURE_NAMES}
    row.update(entity_id="session-1", event_time_s=5.0, winding_margin_c=None)
    monkeypatch.setattr("src.feature_store.online.read_frame", lambda conn, query: pd.DataFrame([row]))

    materialize(conn=None, client=client)

    # Признак, которого в новой записи нет, не остается от прежней.
    assert "winding_margin_c" not in store.get_features("session-1")
    assert store.get_features("session-1")["event_time_s"] == 5.0
