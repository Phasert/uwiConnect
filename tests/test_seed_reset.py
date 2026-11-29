import pytest
from sqlalchemy.exc import OperationalError

import app.seed as seed_module


def test_seed_reset_continues_after_missing_schema_but_propagates_init_failure(
    monkeypatch,
) -> None:
    drop_error = OperationalError(
        "DROP TABLE user",
        {},
        RuntimeError("no such table: user"),
    )
    initialization_error = RuntimeError("schema initialization failed")
    ensure_calls = []

    def fail_drop() -> None:
        raise drop_error

    def fail_initialization() -> None:
        ensure_calls.append(True)
        raise initialization_error

    monkeypatch.setattr(seed_module, "drop_all", fail_drop)
    monkeypatch.setattr(seed_module, "ensure_db_and_tables", fail_initialization)

    with pytest.raises(RuntimeError) as raised:
        seed_module.seed(reset=True)

    assert raised.value is initialization_error
    assert ensure_calls == [True]


def test_seed_reset_propagates_unexpected_drop_error(monkeypatch) -> None:
    drop_error = ValueError("unexpected drop failure")
    ensure_calls = []

    def fail_drop() -> None:
        raise drop_error

    monkeypatch.setattr(seed_module, "drop_all", fail_drop)
    monkeypatch.setattr(
        seed_module,
        "ensure_db_and_tables",
        lambda: ensure_calls.append(True),
    )

    with pytest.raises(ValueError) as raised:
        seed_module.seed(reset=True)

    assert raised.value is drop_error
    assert ensure_calls == []
