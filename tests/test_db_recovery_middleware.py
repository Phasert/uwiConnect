import asyncio

import pytest
from sqlalchemy.exc import OperationalError
from starlette.requests import Request
from starlette.responses import Response

from app.database import is_db_not_ready_error
from app.main import recover_uninitialized_db


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/health",
            "raw_path": b"/health",
            "query_string": b"",
            "headers": [],
            "client": ("testclient", 12345),
            "server": ("testserver", 80),
        }
    )


def _uninitialized_database_error() -> OperationalError:
    return OperationalError(
        "SELECT * FROM user",
        {},
        RuntimeError("no such table: user"),
    )


def test_uninitialized_database_recovers_and_retries_request(monkeypatch) -> None:
    database_error = _uninitialized_database_error()
    assert is_db_not_ready_error(database_error)
    recovery_errors = []
    monkeypatch.setattr(
        "app.database.recover_if_uninitialized",
        lambda _exc: recovery_errors.append(_exc) or True,
    )
    response = Response("recovered")
    calls = 0

    async def call_next(_request: Request) -> Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise database_error
        return response

    result = asyncio.run(recover_uninitialized_db(_request(), call_next))

    assert result is response
    assert calls == 2
    assert recovery_errors == [database_error]


def test_failed_database_recovery_propagates_initialization_error(monkeypatch) -> None:
    database_error = _uninitialized_database_error()
    recovery_error = RuntimeError("schema initialization failed")

    def fail_recovery(_exc: Exception) -> bool:
        raise recovery_error

    monkeypatch.setattr("app.database.recover_if_uninitialized", fail_recovery)

    async def call_next(_request: Request) -> Response:
        raise database_error

    with pytest.raises(RuntimeError) as raised:
        asyncio.run(recover_uninitialized_db(_request(), call_next))

    assert raised.value is recovery_error


def test_unrelated_retry_error_is_not_converted_to_redirect(monkeypatch) -> None:
    database_error = _uninitialized_database_error()
    request_error = ValueError("unrelated request failure")
    calls = 0
    monkeypatch.setattr(
        "app.database.recover_if_uninitialized",
        lambda _exc: True,
    )

    async def call_next(_request: Request) -> Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise database_error
        raise request_error

    with pytest.raises(ValueError) as raised:
        asyncio.run(recover_uninitialized_db(_request(), call_next))

    assert raised.value is request_error
    assert calls == 2
