from ari_sofar.storage import Store


def test_database_schema_and_export(tmp_path):
    store = Store(tmp_path / "evidence.sqlite")
    assert store.db.execute("pragma journal_mode").fetchone()[0].lower() == "wal"
    assert store.status() == []
    store.close()
