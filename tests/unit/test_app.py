from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.websockets import WebSocket

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from sapporo.auth import AuthConfig
    from sapporo.config import AppConfig
    from sapporo.schemas import ExecutableWorkflows, ServiceInfo


# === Helper ===


def _create_error_test_app(mocker: "MockerFixture", debug: bool = False) -> TestClient:
    """Create a minimal app with fix_error_handler for testing error responses."""
    from sapporo.app import fix_error_handler
    from sapporo.config import AppConfig

    config = AppConfig(debug=debug)
    mocker.patch("sapporo.app.get_config", return_value=config)

    app = FastAPI()

    @app.get("/raise-http-404")
    async def _raise_http_404() -> None:
        raise StarletteHTTPException(status_code=404, detail="Not found")

    @app.get("/raise-runtime-error")
    async def _raise_runtime_error() -> None:
        msg = "Something went wrong internally"
        raise RuntimeError(msg)

    @app.get("/validate/{item_id}")
    async def _validate_item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    fix_error_handler(app)
    return TestClient(app, raise_server_exceptions=False)


def _create_cors_test_app(allow_origins: list[str] | None = None) -> TestClient:
    """Create a minimal app with CORSMiddleware for testing CORS behavior."""
    from fastapi.middleware.cors import CORSMiddleware

    app = FastAPI()

    @app.get("/hello")
    async def _hello() -> dict[str, str]:
        return {"msg": "hello"}

    @app.websocket("/ws")
    async def _websocket_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("hello")
        await websocket.close()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins or ["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    return TestClient(app)


def _create_security_headers_test_app() -> TestClient:
    """Create a minimal app with SecurityHeadersMiddleware for testing."""
    from sapporo.app import SecurityHeadersMiddleware

    app = FastAPI()

    @app.get("/hello")
    async def _hello() -> dict[str, str]:
        return {"msg": "hello"}

    @app.get("/error")
    async def _error() -> dict[str, str]:
        msg = "test error"
        raise StarletteHTTPException(status_code=500, detail=msg)

    app.add_middleware(SecurityHeadersMiddleware)
    return TestClient(app, raise_server_exceptions=False)


def _make_auth_config(
    auth_enabled: bool = False,
    idp_provider: str = "sapporo",
    secret_key: str = "sapporo_test_secret_key_for_unit_tests",  # noqa: S107
    client_mode: str = "public",
    client_id: str | None = "test-client",
    client_secret: str | None = "test-secret",  # noqa: S107
) -> "AuthConfig":
    from sapporo.auth import AuthConfig, AuthUser, ExternalAuthConfig, SapporoAuthConfig

    return AuthConfig(
        auth_enabled=auth_enabled,
        idp_provider=idp_provider,
        sapporo_auth_config=SapporoAuthConfig(
            secret_key=secret_key,
            expires_delta_hours=24,
            users=[AuthUser(username="test", password_hash="$argon2id$v=19$m=65536,t=3,p=4$dummy$dummy")],
        ),
        external_config=ExternalAuthConfig(
            idp_url="https://example.com/realms/test",
            jwt_audience="account",
            client_mode=client_mode,
            client_id=client_id,
            client_secret=client_secret,
        ),
    )


def _setup_init_mocks_through_service_info(
    mocker: "MockerFixture",
    tmp_path: Path,
    *,
    debug: bool = False,
) -> "AppConfig":
    """Set up mocks so init_app_state passes service_info validation."""
    from sapporo.config import AppConfig

    si_path = tmp_path / "service_info.json"
    si_path.write_text("{}", encoding="utf-8")
    ac_path = tmp_path / "auth_config.json"
    ac_path.write_text("{}", encoding="utf-8")

    config = AppConfig(run_dir=tmp_path, service_info=si_path, auth_config=ac_path, debug=debug)
    mocker.patch("sapporo.app.get_config", return_value=config)
    mocker.patch("sapporo.app.create_service_info", return_value=MagicMock())
    return config


def _setup_init_mocks_through_executable_wfs(
    mocker: "MockerFixture",
    tmp_path: Path,
    *,
    debug: bool = False,
    executable_wfs: "ExecutableWorkflows | None" = None,
) -> "AppConfig":
    """Set up mocks so init_app_state passes service_info + executable_wfs validation."""
    from sapporo.schemas import ExecutableWorkflows

    config = _setup_init_mocks_through_service_info(mocker, tmp_path, debug=debug)
    mocker.patch(
        "sapporo.app.create_executable_wfs",
        return_value=executable_wfs or ExecutableWorkflows(workflows=[]),
    )
    return config


def _service_info_with_default_params(
    mocker: "MockerFixture", tmp_path: Path, params: list[dict[str, str]]
) -> "ServiceInfo":
    """Build a ServiceInfo from a service_info.json that sets default_workflow_engine_parameters of snakemake."""
    import json

    from sapporo.config import AppConfig
    from sapporo.factory import create_service_info

    si_path = tmp_path / "service_info_with_defaults.json"
    si_path.write_text(json.dumps({"default_workflow_engine_parameters": {"snakemake": params}}), encoding="utf-8")
    mocker.patch("sapporo.factory.get_config", return_value=AppConfig(run_dir=tmp_path, service_info=si_path))
    create_service_info.cache_clear()
    return create_service_info()


# === fix_error_handler ===


class TestFixErrorHandler:
    def test_http_exception_returns_json_error_response(self, mocker: "MockerFixture") -> None:
        client = _create_error_test_app(mocker)
        res = client.get("/raise-http-404")
        assert res.status_code == 404
        body = res.json()
        assert body["msg"] == "Not found"
        assert body["status_code"] == 404

    def test_validation_error_returns_400(self, mocker: "MockerFixture") -> None:
        client = _create_error_test_app(mocker)
        res = client.get("/validate/not-an-int")
        assert res.status_code == 400
        body = res.json()
        assert body["status_code"] == 400
        assert "msg" in body

    def test_generic_exception_returns_500(self, mocker: "MockerFixture") -> None:
        client = _create_error_test_app(mocker)
        res = client.get("/raise-runtime-error")
        assert res.status_code == 500
        body = res.json()
        assert body["status_code"] == 500

    def test_generic_exception_does_not_leak_details(self, mocker: "MockerFixture") -> None:
        client = _create_error_test_app(mocker)
        res = client.get("/raise-runtime-error")
        body = res.json()
        assert "Something went wrong internally" not in body["msg"]

    def test_debug_mode_logs_http_exception(self, mocker: "MockerFixture") -> None:
        client = _create_error_test_app(mocker, debug=True)
        mock_logger = mocker.patch("sapporo.app.LOGGER")
        client.get("/raise-http-404")
        mock_logger.error.assert_called_once()
        assert mock_logger.error.call_args.kwargs["exc_info"] is not None

    def test_generic_exception_logs_traceback(self, mocker: "MockerFixture") -> None:
        client = _create_error_test_app(mocker)
        mock_logger = mocker.patch("sapporo.app.LOGGER")
        client.get("/raise-runtime-error")
        mock_logger.error.assert_called_once()
        assert mock_logger.error.call_args.kwargs["exc_info"] is not None

    def test_generic_exception_logs_traceback_in_debug_mode(self, mocker: "MockerFixture") -> None:
        client = _create_error_test_app(mocker, debug=True)
        mock_logger = mocker.patch("sapporo.app.LOGGER")
        client.get("/raise-runtime-error")
        mock_logger.error.assert_called_once()
        assert mock_logger.error.call_args.kwargs["exc_info"] is not None


# === CORSMiddleware ===


class TestCORSMiddleware:
    def test_without_origin_header_does_not_return_cors_headers(self) -> None:
        client = _create_cors_test_app()
        res = client.get("/hello")
        assert res.status_code == 200
        assert "access-control-allow-origin" not in res.headers

    def test_with_origin_header_returns_that_origin(self) -> None:
        client = _create_cors_test_app(allow_origins=["http://example.com"])
        res = client.get("/hello", headers={"Origin": "http://example.com"})
        assert res.status_code == 200
        assert res.headers["access-control-allow-origin"] == "http://example.com"

    def test_preflight_options_returns_200(self) -> None:
        client = _create_cors_test_app()
        res = client.options(
            "/hello",
            headers={
                "Origin": "http://example.com",
                "access-control-request-method": "GET",
            },
        )
        assert res.status_code == 200

    def test_with_cookie_and_wildcard_origin_returns_wildcard(self) -> None:
        client = _create_cors_test_app()
        res = client.get(
            "/hello",
            headers={
                "Origin": "http://example.com",
                "Cookie": "session=abc123",
            },
        )
        assert res.headers["access-control-allow-origin"] == "*"

    def test_non_http_scope_passes_through(self) -> None:
        client = _create_cors_test_app()
        with client.websocket_connect("/ws") as ws:
            data = ws.receive_text()
            assert data == "hello"


# === SecurityHeadersMiddleware ===


class TestSecurityHeaders:
    def test_security_headers_present_on_success(self) -> None:
        client = _create_security_headers_test_app()
        res = client.get("/hello")
        assert res.status_code == 200
        assert res.headers["X-Content-Type-Options"] == "nosniff"
        assert res.headers["X-Frame-Options"] == "DENY"
        assert res.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"

    def test_security_headers_present_on_error(self) -> None:
        client = _create_security_headers_test_app()
        res = client.get("/error")
        assert res.status_code == 500
        assert res.headers["X-Content-Type-Options"] == "nosniff"
        assert res.headers["X-Frame-Options"] == "DENY"
        assert res.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"


# === init_app_state ===


class TestInitAppState:
    def test_missing_service_info_raises_file_not_found_error(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.app import init_app_state
        from sapporo.config import AppConfig

        config = AppConfig(
            run_dir=tmp_path,
            service_info=tmp_path / "nonexistent.json",
        )
        mocker.patch("sapporo.app.get_config", return_value=config)

        with pytest.raises(FileNotFoundError, match="Service info file not found"):
            init_app_state()

    def test_invalid_service_info_raises_value_error(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.app import init_app_state
        from sapporo.config import AppConfig

        si_path = tmp_path / "service_info.json"
        si_path.write_text("{}", encoding="utf-8")
        config = AppConfig(run_dir=tmp_path, service_info=si_path)
        mocker.patch("sapporo.app.get_config", return_value=config)
        mocker.patch("sapporo.app.create_service_info", side_effect=ValueError("bad"))

        with pytest.raises(ValueError, match="Service info file is invalid"):
            init_app_state()

    def test_missing_auth_config_raises_file_not_found_error(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.app import init_app_state

        config = _setup_init_mocks_through_executable_wfs(mocker, tmp_path)
        config.auth_config = tmp_path / "nonexistent_auth.json"

        with pytest.raises(FileNotFoundError, match="Auth config file not found"):
            init_app_state()

    @pytest.mark.parametrize("debug", [False, True])
    @pytest.mark.parametrize(
        "secret_key",
        ["sapporo_secret_key_please_change_this", "secret", "a" * 31],
    )
    def test_auth_enabled_weak_secret_raises_value_error_also_in_debug_mode(
        self, mocker: "MockerFixture", tmp_path: Path, debug: bool, secret_key: str
    ) -> None:
        from sapporo.app import init_app_state

        _setup_init_mocks_through_executable_wfs(mocker, tmp_path, debug=debug)
        mocker.patch(
            "sapporo.app.get_auth_config",
            return_value=_make_auth_config(auth_enabled=True, secret_key=secret_key),
        )

        with pytest.raises(ValueError, match="Auth config file is invalid") as exc_info:
            init_app_state()
        assert "Weak secret_key" in str(exc_info.value.__cause__)

    def test_auth_enabled_secret_of_32_characters_succeeds(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.app import init_app_state

        _setup_init_mocks_through_executable_wfs(mocker, tmp_path)
        mocker.patch(
            "sapporo.app.get_auth_config",
            return_value=_make_auth_config(auth_enabled=True, secret_key="a" * 32),
        )

        init_app_state()  # Should not raise

    def test_auth_disabled_weak_secret_succeeds(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.app import init_app_state

        _setup_init_mocks_through_executable_wfs(mocker, tmp_path)
        mocker.patch(
            "sapporo.app.get_auth_config",
            return_value=_make_auth_config(auth_enabled=False, secret_key="sapporo_secret_key_please_change_this"),
        )

        init_app_state()  # Should not raise

    @pytest.mark.parametrize(
        "param",
        [
            {"name": "--cores", "type": "int", "default_value": "1; rm -rf /"},
            {"name": "--cores$(id)", "type": "int", "default_value": "1"},
        ],
    )
    def test_default_engine_param_with_forbidden_characters_raises_value_error(
        self, mocker: "MockerFixture", tmp_path: Path, param: dict[str, str]
    ) -> None:
        from sapporo.app import init_app_state

        _setup_init_mocks_through_executable_wfs(mocker, tmp_path)
        mocker.patch(
            "sapporo.app.create_service_info",
            return_value=_service_info_with_default_params(mocker, tmp_path, [param]),
        )
        mocker.patch("sapporo.app.get_auth_config", return_value=_make_auth_config())

        with pytest.raises(ValueError, match="Service info file is invalid") as exc_info:
            init_app_state()
        assert "forbidden characters" in str(exc_info.value.__cause__)

    def test_default_engine_param_with_safe_values_succeeds(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.app import init_app_state

        _setup_init_mocks_through_executable_wfs(mocker, tmp_path)
        mocker.patch(
            "sapporo.app.create_service_info",
            return_value=_service_info_with_default_params(
                mocker, tmp_path, [{"name": "--cores", "type": "int", "default_value": "1"}, {"name": "--use-conda"}]
            ),
        )
        mocker.patch("sapporo.app.get_auth_config", return_value=_make_auth_config())

        init_app_state()  # Should not raise

    @pytest.mark.parametrize(
        ("default_engines", "message"),
        [
            ({"NO_SUCH_TYPE": "cwltool"}, "workflow_type_versions"),
            ({"CWL": "no-such-engine"}, "workflow_engine_versions"),
        ],
    )
    def test_default_workflow_engines_with_unknown_name_raises_value_error(
        self, mocker: "MockerFixture", tmp_path: Path, default_engines: dict[str, str], message: str
    ) -> None:
        import json

        from sapporo.app import init_app_state
        from sapporo.config import AppConfig
        from sapporo.factory import create_service_info

        si_path = tmp_path / "service_info_with_default_engines.json"
        si_path.write_text(
            json.dumps(
                {
                    "workflow_type_versions": {"CWL": {"workflow_type_version": ["v1.0"]}},
                    "workflow_engine_versions": {"cwltool": {"workflow_engine_version": ["3.1"]}},
                    "default_workflow_engines": default_engines,
                }
            ),
            encoding="utf-8",
        )
        _setup_init_mocks_through_executable_wfs(mocker, tmp_path)
        mocker.patch("sapporo.factory.get_config", return_value=AppConfig(run_dir=tmp_path, service_info=si_path))
        create_service_info.cache_clear()
        mocker.patch("sapporo.app.create_service_info", return_value=create_service_info())
        mocker.patch("sapporo.app.get_auth_config", return_value=_make_auth_config())

        with pytest.raises(ValueError, match="Service info file is invalid") as exc_info:
            init_app_state()
        assert message in str(exc_info.value.__cause__)

    @pytest.mark.parametrize("value", ["true", "1", "yes"])
    def test_insecure_idp_allowed_logs_warning(
        self, mocker: "MockerFixture", tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        from sapporo.app import init_app_state

        _setup_init_mocks_through_executable_wfs(mocker, tmp_path)
        mocker.patch("sapporo.app.get_auth_config", return_value=_make_auth_config())
        monkeypatch.setenv("SAPPORO_ALLOW_INSECURE_IDP", value)
        mock_logger = mocker.patch("sapporo.app.LOGGER")

        init_app_state()

        assert any("SAPPORO_ALLOW_INSECURE_IDP" in str(call) for call in mock_logger.warning.call_args_list)

    @pytest.mark.parametrize("value", [None, "false", ""])
    def test_insecure_idp_not_allowed_does_not_log_warning(
        self, mocker: "MockerFixture", tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str | None
    ) -> None:
        from sapporo.app import init_app_state

        _setup_init_mocks_through_executable_wfs(mocker, tmp_path)
        mocker.patch("sapporo.app.get_auth_config", return_value=_make_auth_config())
        if value is None:
            monkeypatch.delenv("SAPPORO_ALLOW_INSECURE_IDP", raising=False)
        else:
            monkeypatch.setenv("SAPPORO_ALLOW_INSECURE_IDP", value)
        mock_logger = mocker.patch("sapporo.app.LOGGER")

        init_app_state()

        assert not any("SAPPORO_ALLOW_INSECURE_IDP" in str(call) for call in mock_logger.warning.call_args_list)

    def test_external_confidential_missing_secret_raises_value_error(
        self, mocker: "MockerFixture", tmp_path: Path
    ) -> None:
        from sapporo.app import init_app_state

        _setup_init_mocks_through_executable_wfs(mocker, tmp_path)
        mocker.patch(
            "sapporo.app.get_auth_config",
            return_value=_make_auth_config(
                auth_enabled=True,
                idp_provider="external",
                client_mode="confidential",
                client_id=None,
                client_secret=None,
            ),
        )

        with pytest.raises(ValueError, match="Auth config file is invalid"):
            init_app_state()

    def test_invalid_workflow_url_raises_value_error(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.app import init_app_state
        from sapporo.schemas import ExecutableWorkflows

        _setup_init_mocks_through_service_info(mocker, tmp_path)
        mocker.patch(
            "sapporo.app.create_executable_wfs",
            return_value=ExecutableWorkflows(workflows=["ftp://bad.example.com/wf.cwl"]),
        )

        with pytest.raises(ValueError, match="Executable workflows file is invalid"):
            init_app_state()

    def test_valid_config_succeeds(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.app import init_app_state

        _setup_init_mocks_through_executable_wfs(mocker, tmp_path)
        mocker.patch("sapporo.app.get_auth_config", return_value=_make_auth_config())

        init_app_state()  # Should not raise


# === main ===


class TestMain:
    def test_main_calls_uvicorn_run_with_factory(self, mocker: "MockerFixture") -> None:
        from sapporo.app import main
        from sapporo.config import AppConfig

        config = AppConfig()
        mocker.patch("sapporo.app.get_config", return_value=config)
        mocker.patch("sapporo.app.init_app_state")
        mock_uvicorn = mocker.patch("sapporo.app.uvicorn.run")

        main()

        mock_uvicorn.assert_called_once()
        _, kwargs = mock_uvicorn.call_args
        assert mock_uvicorn.call_args[0][0] == "sapporo.app:create_app"
        assert kwargs["factory"] is True

    def test_main_debug_mode_enables_reload(self, mocker: "MockerFixture") -> None:
        from sapporo.app import main
        from sapporo.config import AppConfig

        config = AppConfig(debug=True)
        mocker.patch("sapporo.app.get_config", return_value=config)
        mocker.patch("sapporo.app.init_app_state")
        mock_uvicorn = mocker.patch("sapporo.app.uvicorn.run")

        main()

        _, kwargs = mock_uvicorn.call_args
        assert kwargs["reload"] is True


# === _run_maintenance_task ===


class TestRunMaintenanceTask:
    @pytest.mark.asyncio
    async def test_runs_the_function(self) -> None:
        from sapporo.app import _run_maintenance_task

        calls: list[int] = []

        def record() -> None:
            calls.append(1)

        await _run_maintenance_task(record)

        assert calls == [1]

    @pytest.mark.asyncio
    async def test_logs_and_swallows_exception(self, mocker: "MockerFixture") -> None:
        from sapporo.app import _run_maintenance_task

        def failing() -> None:
            msg = "boom"
            raise RuntimeError(msg)

        mock_exception = mocker.patch("sapporo.app.LOGGER.exception")

        await _run_maintenance_task(failing)

        mock_exception.assert_called_once()
        assert "failing" in str(mock_exception.call_args)
