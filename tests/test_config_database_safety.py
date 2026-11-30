from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from csrf_test_helpers import csrf_token_from_html
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware

from app.routers import router, server_config, static_files

CONFIG_PASSWORD = "test-config-password"


@pytest.fixture
def config_client() -> Iterator[TestClient]:
    test_app = FastAPI(
        middleware=[
            Middleware(SessionMiddleware, secret_key="test-session-secret")
        ]
    )
    test_app.include_router(router)
    test_app.mount("/static", static_files, name="static")
    with TestClient(test_app) as client:
        yield client


def _unlock(client: TestClient) -> str:
    token = csrf_token_from_html(client.get("/config/login").text)
    response = client.post(
        "/config/login",
        data={"password": CONFIG_PASSWORD, "csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    return token


def _settings(monkeypatch, *, env: str) -> None:
    monkeypatch.setattr(
        server_config,
        "get_settings",
        lambda: SimpleNamespace(config_password=CONFIG_PASSWORD, env=env),
    )


def test_production_rejects_table_drop_before_database_calls(
    config_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, env="production")
    drop = Mock()
    ensure = Mock()
    seed = Mock(return_value=(0, 0))
    monkeypatch.setattr(server_config, "drop_all", drop)
    monkeypatch.setattr(server_config, "ensure_db_and_tables", ensure)
    monkeypatch.setattr(server_config, "_seed_demo_users", seed)
    token = _unlock(config_client)

    response = config_client.post(
        "/config/actions/reinit-db",
        data={
            "csrf_token": token,
            "drop": "1",
            "confirm_drop": "DROP",
            "seed": "1",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    drop.assert_not_called()
    ensure.assert_not_called()
    seed.assert_not_called()


def test_table_drop_requires_exact_confirmation_in_development(
    config_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, env="development")
    drop_calls = []
    ensure_calls = []
    monkeypatch.setattr(server_config, "drop_all", lambda: drop_calls.append(True))
    monkeypatch.setattr(
        server_config, "ensure_db_and_tables", lambda: ensure_calls.append(True)
    )
    token = _unlock(config_client)

    response = config_client.post(
        "/config/actions/reinit-db",
        data={"csrf_token": token, "drop": "1", "confirm_drop": "drop"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert drop_calls == []
    assert ensure_calls == []


def test_confirmed_development_table_drop_calls_only_mocked_operations(
    config_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, env="development")
    drop_calls = []
    ensure_calls = []
    seed_calls = []
    monkeypatch.setattr(server_config, "drop_all", lambda: drop_calls.append(True))
    monkeypatch.setattr(
        server_config, "ensure_db_and_tables", lambda: ensure_calls.append(True)
    )
    monkeypatch.setattr(
        server_config, "_seed_demo_users", lambda: seed_calls.append(True) or (1, 0)
    )
    token = _unlock(config_client)

    response = config_client.post(
        "/config/actions/reinit-db",
        data={
            "csrf_token": token,
            "drop": "1",
            "confirm_drop": "DROP",
            "seed": "1",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert drop_calls == [True]
    assert ensure_calls == [True]
    assert seed_calls == [True]
