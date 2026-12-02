"""Тесты хранилища признаков без внешних сервисов."""

import pandas as pd
import pytest

from src.config import PROJECT_ROOT
from src.feature_store import scrape
from src.feature_store.offline import FEATURE_NAMES, FEATURES, _check_names, entity_id
from src.feature_store.online import KEY_PREFIX, OnlineFeatureStore, materialize
from src.features.build import feature_names

FIXTURE = PROJECT_ROOT / "tests" / "fixtures" / "insulation_system_excerpt.html"


# Сбор справочника с веб-страницы


def test_parse_insulation_classes_from_saved_page():
    classes = scrape.parse_insulation_classes(FIXTURE.read_text(encoding="utf-8"))

    assert list(classes.columns) == scrape.COLUMNS
    by_class = classes.set_index("thermal_class")
    assert by_class.loc[155, "letter"] == "F"
    assert by_class.loc[155, "max_hot_spot_c"] == 155.0
    assert by_class.loc[180, "letter"] == "H"
    assert classes["thermal_class"].is_monotonic_increasing
    # Строка без обозначения класса по IEC (только буква S) в справочник не попадает.
    assert 240 not in by_class.index
    assert "[" not in "".join(classes["materials"].dropna())


def test_parse_skips_unrelated_tables_and_reports_missing_table():
    with pytest.raises(ValueError, match="не найдена"):
        scrape.parse_insulation_classes("<table><tr><th>A</th></tr><tr><td>1</td></tr></table>")


def test_snapshot_roundtrip(tmp_path):
    classes = scrape.parse_insulation_classes(FIXTURE.read_text(encoding="utf-8"))
    path = tmp_path / "nested" / "classes.csv"

    scrape.save_snapshot(classes, path)
    loaded = scrape.load_snapshot(path)

    assert list(loaded["thermal_class"]) == list(classes["thermal_class"])
    assert loaded["max_hot_spot_c"].tolist() == classes["max_hot_spot_c"].tolist()


def test_repository_snapshot_is_usable():
    classes = scrape.load_snapshot()

    assert {130, 155, 180} <= set(classes["thermal_class"])


def test_scrape_falls_back_to_snapshot_when_network_fails(monkeypatch, capsys):
    def no_network(*args, **kwargs):
        raise ConnectionError("нет сети")

    monkeypatch.setattr(scrape, "fetch_page", no_network)

    classes = scrape.scrape(conn=None, use_network=True)

    assert 155 in set(classes["thermal_class"])
    assert "используется сохраненный файл" in capsys.readouterr().out


def test_scrape_uses_page_when_available(monkeypatch, tmp_path):
    monkeypatch.setattr(scrape, "fetch_page", lambda *a, **k: FIXTURE.read_text(encoding="utf-8"))
    saved = {}
    monkeypatch.setattr(scrape, "save_snapshot", lambda classes, path=None: saved.update(n=len(classes)))

    classes = scrape.scrape(conn=None)

    assert saved["n"] == len(classes) == 9


class RecordingConnection:
    """Запоминает строки, переданные в базу."""

    def __init__(self):
        self.rows, self.commits = [], 0

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def executemany(self, sql, rows):
        self.rows = list(rows)

    def commit(self):
        self.commits += 1


def test_save_classes_converts_missing_values():
    classes = scrape.parse_insulation_classes(FIXTURE.read_text(encoding="utf-8"))
    conn = RecordingConnection()

    written = scrape.save_classes(conn, classes)

    assert written == 9 and conn.commits == 1
    last = conn.rows[-1]
    assert last[0] == 250 and last[1] is None       # у класса 250 нет буквенного обозначения
    assert all(row[4] == scrape.SOURCE_URL for row in conn.rows)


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
