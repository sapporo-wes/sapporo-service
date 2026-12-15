import importlib
import json
import logging
import os
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.unit.conftest import (
    create_run_dir,
    create_test_client,
    default_auth_config_dict,
    wes_schema_errors,
    write_auth_config,
)

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


# === Helper ===


def _post_run_form(client: TestClient, **overrides: Any) -> Any:
    """Submit POST /runs with form data and return the response."""
    defaults = {
        "workflow_type": "CWL",
        "workflow_type_version": "v1.0",
        "workflow_engine": "cwltool",
        "workflow_url": "https://example.com/wf.cwl",
    }
    defaults.update(overrides)
    return client.post("/runs", data=defaults)


def _post_run_json(client: TestClient, **overrides: Any) -> Any:
    """Submit POST /runs with JSON body and return the response."""
    defaults: dict[str, Any] = {
        "workflow_type": "CWL",
        "workflow_type_version": "v1.0",
        "workflow_engine": "cwltool",
        "workflow_url": "https://example.com/wf.cwl",
    }
    defaults.update(overrides)
    return client.post("/runs", json=defaults)


def _client_with_mock_run_tasks(mocker: "MockerFixture", tmp_path: Path) -> TestClient:
    """Create a test client with run lifecycle tasks mocked out."""
    mocker.patch("sapporo.routers.post_run_task")
    mocker.patch("sapporo.routers.cancel_run_task")
    mocker.patch("sapporo.routers.delete_run_task")
    mocker.patch("sapporo.routers.bulk_delete_run_tasks")
    return create_test_client(mocker, tmp_path)


def _clear_module_caches() -> None:
    """Clear @cache-decorated functions via current module attributes.

    Unlike conftest._do_clear_caches which uses imported function references
    (which become stale after importlib.reload), this helper always accesses
    the current module attribute, so it works correctly across reloads.
    """
    import sapporo.auth
    import sapporo.config
    import sapporo.database
    import sapporo.factory

    sapporo.config.get_config.cache_clear()
    sapporo.config._load_pkg_dir.cache_clear()
    sapporo.config._load_ga4gh_wes_spec.cache_clear()
    sapporo.factory.create_service_info.cache_clear()
    sapporo.factory.create_executable_wfs.cache_clear()
    sapporo.auth.get_auth_config.cache_clear()
    sapporo.auth.clear_external_auth_caches()
    sapporo.database.create_db_engine.cache_clear()


# === Fixture: auth-enabled client via module reload ===


@pytest.fixture
def auth_env(tmp_path: Path) -> Generator[tuple[TestClient, Path], None, None]:
    """Create a TestClient with real auth enforcement enabled.

    auth_depends_factory() is evaluated once at module import time, baking
    ``Depends(lambda: None)`` (auth disabled) into every endpoint's default
    parameter.  To test endpoints with auth enforcement we must:

    1. Write an auth_config with ``auth_enabled=True`` and set env vars so
       ``get_config()`` picks up the right paths.
    2. Clear all @cache functions.
    3. ``importlib.reload`` the module chain (auth → routers → app) so that
       ``auth_depends_factory()`` re-evaluates and returns
       ``Depends(password_bearer)``.
    4. Initialize the DB and build the app from the reloaded modules.

    Yields ``(client, run_dir)`` so tests can create run directories.
    """
    import sapporo.app
    import sapporo.auth
    import sapporo.database
    import sapporo.routers

    auth_dict = default_auth_config_dict()
    auth_dict["auth_enabled"] = True
    ac_path = write_auth_config(tmp_path, auth_dict)

    os.environ["SAPPORO_AUTH_CONFIG"] = str(ac_path)
    os.environ["SAPPORO_RUN_DIR"] = str(tmp_path)

    _clear_module_caches()

    importlib.reload(sapporo.auth)
    importlib.reload(sapporo.routers)
    importlib.reload(sapporo.app)

    sapporo.database.create_db_engine.cache_clear()
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    sapporo.database.init_db()

    client = TestClient(sapporo.app.create_app())

    yield client, tmp_path

    # Cleanup: restore default (auth-disabled) module state.
    os.environ.pop("SAPPORO_AUTH_CONFIG", None)
    os.environ.pop("SAPPORO_RUN_DIR", None)
    _clear_module_caches()
    importlib.reload(sapporo.auth)
    importlib.reload(sapporo.routers)
    importlib.reload(sapporo.app)


def _get_auth_token(client: TestClient) -> str:
    """Obtain a JWT token from POST /token with the default test credentials."""
    res = client.post(
        "/token",
        data={"username": "test-user", "password": "sapporo-test-password"},
    )
    assert res.status_code == 200
    token: str = res.json()["access_token"]
    return token


# === GET /service-info ===


class TestGetServiceInfo:
    def test_returns_200_with_service_info(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = create_test_client(mocker, tmp_path)
        res = client.get("/service-info")
        assert res.status_code == 200
        body = res.json()
        assert "workflow_type_versions" in body
        assert "workflow_engine_versions" in body

    def test_contains_system_state_counts(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = create_test_client(mocker, tmp_path)
        res = client.get("/service-info")
        body = res.json()
        assert "system_state_counts" in body
        assert isinstance(body["system_state_counts"], dict)

    def test_default_workflow_engine_parameters_is_array_with_workflow_engine(
        self, mocker: "MockerFixture", tmp_path: Path
    ) -> None:
        client = create_test_client(mocker, tmp_path)

        body = client.get("/service-info").json()

        assert body["default_workflow_engine_parameters"] == [
            {"name": "--cores", "type": "int", "default_value": "1", "workflow_engine": "snakemake"}
        ]

    def test_optional_field_without_value_is_omitted(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = create_test_client(mocker, tmp_path)

        body = client.get("/service-info").json()

        assert "environment" not in body
        assert None not in body.values()

    def test_default_type_is_ga4gh_wes(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.config import SAPPORO_WES_SPEC_VERSION

        client = create_test_client(mocker, tmp_path)

        body = client.get("/service-info").json()

        assert body["type"] == {"group": "org.ga4gh", "artifact": "wes", "version": "1.1.0"}
        assert body["supported_wes_versions"] == ["1.1.0", f"sapporo-wes-{SAPPORO_WES_SPEC_VERSION}"]

    def test_default_workflow_engines_are_returned(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = create_test_client(mocker, tmp_path)

        body = client.get("/service-info").json()

        assert body["default_workflow_engines"]["CWL"] == "cwltool"
        assert set(body["default_workflow_engines"]) <= set(body["workflow_type_versions"])
        assert set(body["default_workflow_engines"].values()) <= set(body["workflow_engine_versions"])


# === Conformance to the GA4GH WES 1.1.0 schema ===

# The states that WES 1.1.0 defines. DELETING and DELETED are additions of sapporo-wes.
_WES_STATES = [
    "UNKNOWN",
    "QUEUED",
    "INITIALIZING",
    "RUNNING",
    "PAUSED",
    "COMPLETE",
    "EXECUTOR_ERROR",
    "SYSTEM_ERROR",
    "CANCELED",
    "CANCELING",
    "PREEMPTED",
]


class TestWesConformance:
    """Every response of a WES endpoint validates against the schema of the bundled WES 1.1.0 specification."""

    def test_validator_rejects_the_responses_of_sapporo_wes_2_1_0(self) -> None:
        # Guards the checker itself: a validator that accepts everything would make the tests below pass
        assert wes_schema_errors("RunListResponse", {"runs": [], "next_page_token": None}) == [
            "next_page_token: None is not of type 'string'"
        ]
        assert wes_schema_errors("RunLog", {"outputs": [{"file_name": "a", "file_url": "b"}]}) == [
            "outputs: [{'file_name': 'a', 'file_url': 'b'}] is not of type 'object'"
        ]
        assert "environment: None is not of type 'string'" in wes_schema_errors("ServiceInfo", {"environment": None})

    def test_service_info(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        _post_run_form(client)

        res = client.get("/service-info")

        assert res.status_code == 200
        assert wes_schema_errors("ServiceInfo", res.json()) == []

    def test_service_info_built_from_an_empty_file(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.config import AppConfig

        si_path = tmp_path / "service_info.json"
        si_path.write_text("{}", encoding="utf-8")
        (tmp_path / "runs").mkdir()
        client = create_test_client(mocker, tmp_path / "runs", AppConfig(service_info=si_path))

        assert wes_schema_errors("ServiceInfo", client.get("/service-info").json()) == []

    @pytest.mark.parametrize("latest", ["false", "true"])
    def test_list_runs(self, mocker: "MockerFixture", tmp_path: Path, latest: str) -> None:
        from sapporo.database import init_db

        client = _client_with_mock_run_tasks(mocker, tmp_path)
        assert wes_schema_errors("RunListResponse", client.get("/runs", params={"latest": latest}).json()) == []

        for i, state in enumerate(_WES_STATES):
            create_run_dir(
                tmp_path,
                f"aabbccdd-0000-0000-0000-00000000d0{i:02d}",
                state=state,
                end_time="2024-01-15T10:35:00" if state == "COMPLETE" else None,
                tags={"project": "wes"},
            )
        init_db()

        first = client.get("/runs", params={"latest": latest, "page_size": 4}).json()
        second = client.get("/runs", params={"latest": latest, "page_token": first["next_page_token"]}).json()

        assert len(first["runs"]) == 4
        assert first["total_runs"] == len(_WES_STATES)
        assert wes_schema_errors("RunListResponse", first) == []
        assert wes_schema_errors("RunListResponse", second) == []

    def test_run_from_submission_to_status_and_cancel(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        posted = client.post(
            "/runs",
            data={
                "workflow_type": "CWL",
                "workflow_type_version": "v1.0",
                "workflow_url": "https://example.com/wf.cwl",
            },
        )
        run_id = posted.json()["run_id"]

        assert wes_schema_errors("RunId", posted.json()) == []
        assert wes_schema_errors("RunLog", client.get(f"/runs/{run_id}").json()) == []
        assert wes_schema_errors("RunStatus", client.get(f"/runs/{run_id}/status").json()) == []
        assert wes_schema_errors("TaskListResponse", client.get(f"/runs/{run_id}/tasks").json()) == []
        assert wes_schema_errors("RunId", client.post(f"/runs/{run_id}/cancel").json()) == []

    def test_finished_run_log(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000d101"
        create_run_dir(
            tmp_path,
            run_id,
            state="COMPLETE",
            start_time="2024-01-15T10:30:00Z",
            end_time="2024-01-15T10:35:00",
            exit_code="0",
            cmd="docker run cwltool wf.cwl",
            stdout_content="out",
            stderr_content="err",
            run_request_dict={
                "workflow_params": {"message": "Hello", "optional": None},
                "workflow_type": "CWL",
                "workflow_type_version": "v1.0",
                "tags": {"project": "wes"},
                "workflow_engine": "cwltool",
                "workflow_engine_version": None,
                "workflow_engine_parameters": None,
                "workflow_url": "hello.cwl",
            },
            outputs_json=[
                {"file_name": "hello.txt", "file_url": f"http://localhost:1122/runs/{run_id}/outputs/hello.txt"}
            ],
        )

        body = client.get(f"/runs/{run_id}").json()

        assert wes_schema_errors("RunLog", body) == []
        assert body["request"]["workflow_params"] == {"message": "Hello", "optional": None}
        assert body["run_log"]["end_time"] == "2024-01-15T10:35:00Z"
        assert isinstance(body["outputs"], dict)

    @pytest.mark.parametrize(
        ("path", "status_code"),
        [
            ("/runs/00000000-0000-0000-0000-ffffffffffff", 404),
            ("/runs/does-not-exist", 404),
            ("/runs/does-not-exist/status", 404),
            ("/runs/does-not-exist/tasks", 404),
            ("/runs/does-not-exist/tasks/some-task-id", 404),
            ("/runs?page_size=0", 400),
            ("/runs?page_token=broken", 400),
        ],
    )
    def test_error_responses(self, mocker: "MockerFixture", tmp_path: Path, path: str, status_code: int) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        res = client.get(path)

        assert res.status_code == status_code
        assert res.json()["status_code"] == status_code
        assert wes_schema_errors("ErrorResponse", res.json()) == []

    @settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(
        state=st.sampled_from(_WES_STATES),
        optional_files=st.fixed_dictionaries(
            {
                "end_time": st.none() | st.sampled_from(["2024-01-15T10:35:00", "2024-01-15T10:35:00Z", ""]),
                "exit_code": st.none() | st.sampled_from(["0", "1", "138", "not-a-number"]),
                "cmd": st.none() | st.sampled_from(["", "docker run x", "unbalanced 'quote"]),
                "stdout_content": st.none() | st.text(max_size=20),
                "stderr_content": st.none() | st.text(max_size=20),
                "system_logs_content": st.none() | st.sampled_from(["[]", '["a"]', ""]),
                "outputs_json": st.none()
                | st.lists(
                    st.fixed_dictionaries(
                        {"file_name": st.text(min_size=1, max_size=12), "file_url": st.text(max_size=20)}
                    ),
                    max_size=3,
                ),
            }
        ),
        run_request=st.none()
        | st.fixed_dictionaries(
            {
                "workflow_params": st.dictionaries(
                    st.text(max_size=5), st.none() | st.integers() | st.text(max_size=5)
                ),
                "workflow_type": st.just("CWL"),
                "workflow_type_version": st.just("v1.0"),
                "tags": st.none() | st.dictionaries(st.text(max_size=5), st.text(max_size=5), max_size=2),
                "workflow_engine": st.just("cwltool"),
                "workflow_engine_version": st.none() | st.just("3.1"),
                "workflow_engine_parameters": st.none() | st.dictionaries(st.text(max_size=5), st.text(max_size=5)),
                "workflow_url": st.just("https://example.com/wf.cwl"),
            }
        ),
    )
    def test_pbt_run_with_any_set_of_control_files_conforms(
        self,
        mocker: "MockerFixture",
        tmp_path: Path,
        state: str,
        optional_files: dict[str, Any],
        run_request: dict[str, Any] | None,
    ) -> None:
        """Property: whatever control files a run directory holds, its run log, status and summary conform."""
        from uuid import uuid4

        from sapporo.config import RUN_DIR_STRUCTURE
        from sapporo.database import sync_run_db

        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = str(uuid4())
        rd = create_run_dir(tmp_path, run_id, state=state, run_request_dict=run_request, **optional_files)
        if run_request is None:
            rd.joinpath(RUN_DIR_STRUCTURE["run_request"]).unlink()
        sync_run_db(run_id)

        run_log = client.get(f"/runs/{run_id}").json()
        run_list = client.get("/runs", params={"run_ids": run_id}).json()

        assert wes_schema_errors("RunLog", run_log) == []
        assert wes_schema_errors("RunStatus", client.get(f"/runs/{run_id}/status").json()) == []
        assert [run["run_id"] for run in run_list["runs"]] == [run_id]
        assert wes_schema_errors("RunListResponse", run_list) == []


# === GET /runs/{run_id}/logs/stdout and /logs/stderr ===

_LOG_NAMES = ["stdout", "stderr"]


def _create_run_dir_with_log(
    tmp_path: Path, run_id: str, log_name: str, content: bytes, state: str = "COMPLETE"
) -> Path:
    from sapporo.config import RUN_DIR_STRUCTURE

    rd = create_run_dir(tmp_path, run_id, state=state)
    rd.joinpath(RUN_DIR_STRUCTURE[log_name]).write_bytes(content)
    return rd


class TestGetRunLogFile:
    @pytest.mark.parametrize("log_name", _LOG_NAMES)
    def test_returns_log_as_plain_text_without_change(
        self, mocker: "MockerFixture", tmp_path: Path, log_name: str
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000e001"
        content = b"\n  first line\nsecond line\n\n"
        _create_run_dir_with_log(tmp_path, run_id, log_name, content)

        res = client.get(f"/runs/{run_id}/logs/{log_name}")

        assert res.status_code == 200
        assert res.headers["content-type"] == "text/plain; charset=utf-8"
        assert res.headers["content-length"] == str(len(content))
        assert res.content == content

    def test_stdout_and_stderr_are_not_mixed_up(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000e002"
        create_run_dir(tmp_path, run_id, stdout_content="to stdout", stderr_content="to stderr")

        assert client.get(f"/runs/{run_id}/logs/stdout").text == "to stdout"
        assert client.get(f"/runs/{run_id}/logs/stderr").text == "to stderr"

    @pytest.mark.parametrize("log_name", _LOG_NAMES)
    def test_empty_log_returns_200_with_empty_body(
        self, mocker: "MockerFixture", tmp_path: Path, log_name: str
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000e003"
        _create_run_dir_with_log(tmp_path, run_id, log_name, b"", state="RUNNING")

        res = client.get(f"/runs/{run_id}/logs/{log_name}")

        assert res.status_code == 200
        assert res.headers["content-length"] == "0"
        assert res.content == b""

    def test_bytes_that_are_not_utf8_are_returned_as_they_are(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000e004"
        content = b"ok \xff\xfe end\x00\r\n"
        _create_run_dir_with_log(tmp_path, run_id, "stderr", content)

        res = client.get(f"/runs/{run_id}/logs/stderr")

        assert res.status_code == 200
        assert res.content == content

    @pytest.mark.parametrize("offset", [-1, 0, 1])
    @pytest.mark.parametrize("chunks", [1, 3])
    def test_log_around_the_chunk_size_is_returned_completely(
        self, mocker: "MockerFixture", tmp_path: Path, chunks: int, offset: int
    ) -> None:
        from sapporo.run import LOG_CHUNK_SIZE

        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000e005"
        size = LOG_CHUNK_SIZE * chunks + offset
        content = bytes(i % 251 for i in range(size))
        _create_run_dir_with_log(tmp_path, run_id, "stdout", content)

        res = client.get(f"/runs/{run_id}/logs/stdout")

        assert res.status_code == 200
        assert res.headers["content-length"] == str(size)
        assert res.content == content

    @pytest.mark.parametrize("log_name", _LOG_NAMES)
    @pytest.mark.parametrize("state", ["QUEUED", "RUNNING", "DELETED"])
    def test_run_without_the_log_file_returns_404(
        self, mocker: "MockerFixture", tmp_path: Path, state: str, log_name: str
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000e006"
        create_run_dir(tmp_path, run_id, state=state)

        res = client.get(f"/runs/{run_id}/logs/{log_name}")

        assert res.status_code == 404
        assert res.json() == {"msg": f"Log {log_name} not found.", "status_code": 404}
        assert wes_schema_errors("ErrorResponse", res.json()) == []

    @pytest.mark.parametrize(
        "path",
        [
            "/runs/00000000-0000-0000-0000-ffffffffffff/logs/stdout",
            "/runs/00000000-0000-0000-0000-ffffffffffff/logs/stderr",
            "/runs/does-not-exist/logs/stdout",
            "/runs/../logs/stderr",
        ],
    )
    def test_unknown_run_returns_404(self, mocker: "MockerFixture", tmp_path: Path, path: str) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        res = client.get(path)

        assert res.status_code == 404
        assert res.json()["status_code"] == 404

    @pytest.mark.parametrize("log_name", ["", "stdout.log", "STDOUT", "system_logs", "cmd", "../state.txt", "stdout/x"])
    def test_other_log_name_returns_404(self, mocker: "MockerFixture", tmp_path: Path, log_name: str) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000e007"
        create_run_dir(tmp_path, run_id, stdout_content="out", stderr_content="err", cmd="docker run secret-cmd")

        res = client.get(f"/runs/{run_id}/logs/{log_name}")

        assert res.status_code == 404
        assert "secret-cmd" not in res.text

    @pytest.mark.parametrize("log_name", _LOG_NAMES)
    def test_symlinked_log_returns_404(self, mocker: "MockerFixture", tmp_path: Path, log_name: str) -> None:
        from sapporo.config import RUN_DIR_STRUCTURE

        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000e008"
        rd = create_run_dir(tmp_path, run_id)
        secret = tmp_path / "secret.txt"
        secret.write_text("top secret", encoding="utf-8")
        rd.joinpath(RUN_DIR_STRUCTURE[log_name]).symlink_to(secret)

        res = client.get(f"/runs/{run_id}/logs/{log_name}")

        assert res.status_code == 404
        assert "top secret" not in res.text

    def test_fifo_in_place_of_log_returns_404(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.config import RUN_DIR_STRUCTURE

        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000e009"
        rd = create_run_dir(tmp_path, run_id)
        os.mkfifo(rd / RUN_DIR_STRUCTURE["stderr"])

        res = client.get(f"/runs/{run_id}/logs/stderr")

        assert res.status_code == 404

    @pytest.mark.parametrize("method", ["post", "put", "delete"])
    def test_other_method_returns_405(self, mocker: "MockerFixture", tmp_path: Path, method: str) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000e00a"
        rd = create_run_dir(tmp_path, run_id, stdout_content="out")

        res = getattr(client, method)(f"/runs/{run_id}/logs/stdout")

        assert res.status_code == 405
        assert rd.joinpath("stdout.log").read_text(encoding="utf-8") == "out"

    @settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(content=st.binary(max_size=4096), log_name=st.sampled_from(_LOG_NAMES))
    def test_pbt_any_bytes_are_returned_unchanged(
        self, mocker: "MockerFixture", tmp_path: Path, content: bytes, log_name: str
    ) -> None:
        from uuid import uuid4

        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = str(uuid4())
        _create_run_dir_with_log(tmp_path, run_id, log_name, content)

        res = client.get(f"/runs/{run_id}/logs/{log_name}")

        assert res.status_code == 200
        assert res.headers["content-length"] == str(len(content))
        assert res.content == content

    @pytest.mark.parametrize("log_name", _LOG_NAMES)
    def test_with_auth_enabled_no_token_returns_401(self, auth_env: tuple[TestClient, Path], log_name: str) -> None:
        client, run_dir = auth_env
        run_id = "aabbccdd-0000-0000-0000-00000000e00b"
        create_run_dir(run_dir, run_id, username="test-user", stdout_content="out", stderr_content="err")

        res = client.get(f"/runs/{run_id}/logs/{log_name}")

        assert res.status_code == 401
        assert "out" not in res.text
        assert "err" not in res.text

    @pytest.mark.parametrize("log_name", _LOG_NAMES)
    def test_with_auth_enabled_owner_gets_the_log(self, auth_env: tuple[TestClient, Path], log_name: str) -> None:
        client, run_dir = auth_env
        token = _get_auth_token(client)
        run_id = "aabbccdd-0000-0000-0000-00000000e00c"
        create_run_dir(run_dir, run_id, username="test-user", stdout_content="owner log", stderr_content="owner log")

        res = client.get(f"/runs/{run_id}/logs/{log_name}", headers={"Authorization": f"Bearer {token}"})

        assert (res.status_code, res.text) == (200, "owner log")

    @pytest.mark.parametrize("log_name", _LOG_NAMES)
    def test_with_auth_enabled_other_user_gets_403(self, auth_env: tuple[TestClient, Path], log_name: str) -> None:
        client, run_dir = auth_env
        token = _get_auth_token(client)
        run_id = "aabbccdd-0000-0000-0000-00000000e00d"
        create_run_dir(run_dir, run_id, username="other-user", stdout_content="private", stderr_content="private")

        res = client.get(f"/runs/{run_id}/logs/{log_name}", headers={"Authorization": f"Bearer {token}"})

        assert res.status_code == 403
        assert "private" not in res.text


# === OpenAPI document ===


class TestOpenApiDocument:
    def test_optional_fields_do_not_offer_null(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = create_test_client(mocker, tmp_path)

        res = client.get("/openapi.json")

        assert res.status_code == 200
        assert '"type":"null"' not in res.text.replace(" ", "")

    def test_wes_response_fields_keep_their_wes_types(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = create_test_client(mocker, tmp_path)

        schemas = client.get("/openapi.json").json()["components"]["schemas"]

        assert schemas["RunListResponse"]["properties"]["next_page_token"]["type"] == "string"
        assert schemas["RunLog"]["properties"]["outputs"]["type"] == "object"
        assert schemas["RunLog"]["properties"]["task_logs_url"]["type"] == "string"
        assert schemas["ServiceInfo"]["properties"]["default_workflow_engine_parameters"]["type"] == "array"
        assert schemas["Log"]["properties"]["exit_code"]["type"] == "integer"

    def test_post_runs_form_does_not_require_workflow_engine(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = create_test_client(mocker, tmp_path)

        body = client.get("/openapi.json").json()["paths"]["/runs"]["post"]["requestBody"]["content"]
        form = body["multipart/form-data"]["schema"]
        json_schema = client.get("/openapi.json").json()["components"]["schemas"]["RunRequestJson"]

        assert form["required"] == ["workflow_type", "workflow_type_version", "workflow_url"]
        assert "workflow_engine" in form["properties"]
        assert "workflow_engine" not in json_schema["required"]


# === URL prefix ===


class TestUrlPrefix:
    @pytest.mark.parametrize("path", ["/service-info", "/ga4gh/wes/v1/service-info"])
    def test_default_prefix_answers_with_and_without_prefix(
        self, mocker: "MockerFixture", tmp_path: Path, path: str
    ) -> None:
        client = create_test_client(mocker, tmp_path)

        res = client.get(path)

        assert res.status_code == 200
        assert "workflow_type_versions" in res.json()

    @pytest.mark.parametrize("url_prefix", ["/sapporo/api", "/sapporo/api/", "sapporo/api"])
    def test_custom_prefix_answers_with_and_without_prefix(
        self, mocker: "MockerFixture", tmp_path: Path, url_prefix: str
    ) -> None:
        from sapporo.config import AppConfig

        client = create_test_client(mocker, tmp_path, AppConfig(url_prefix=url_prefix))

        assert client.get("/service-info").status_code == 200
        assert client.get("/sapporo/api/service-info").status_code == 200
        assert client.get("/ga4gh/wes/v1/service-info").status_code == 404

    def test_empty_prefix_answers_only_without_prefix(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.config import AppConfig

        client = create_test_client(mocker, tmp_path, AppConfig(url_prefix=""))

        assert client.get("/service-info").status_code == 200
        assert client.get("/ga4gh/wes/v1/service-info").status_code == 404

    @pytest.mark.parametrize("path", ["/ga4gh/wes/v10/service-info", "/ga4gh/wes/v1x", "/ga4gh/wes/v1"])
    def test_path_that_only_looks_like_the_prefix_returns_404(
        self, mocker: "MockerFixture", tmp_path: Path, path: str
    ) -> None:
        client = create_test_client(mocker, tmp_path)

        assert client.get(path).status_code == 404

    @pytest.mark.parametrize("docs_path", ["/docs", "/ga4gh/wes/v1/docs"])
    def test_swagger_ui_loads_the_openapi_document_under_the_prefix(
        self, mocker: "MockerFixture", tmp_path: Path, docs_path: str
    ) -> None:
        client = create_test_client(mocker, tmp_path)

        docs = client.get(docs_path)

        assert docs.status_code == 200
        assert "/ga4gh/wes/v1/openapi.json" in docs.text
        assert client.get("/ga4gh/wes/v1/openapi.json").status_code == 200
        assert client.get("/openapi.json").status_code == 200

    def test_output_file_path_with_reserved_characters_is_served_under_the_prefix(
        self, mocker: "MockerFixture", tmp_path: Path
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000a002"
        create_run_dir(tmp_path, run_id, output_files={"sub dir/a+b (1).txt": "content"})

        res = client.get(f"/ga4gh/wes/v1/runs/{run_id}/outputs/sub%20dir/a%2Bb%20%281%29.txt")

        assert res.status_code == 200
        assert res.text == "content"

    def test_creating_the_app_raises_no_deprecation_warning(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        import warnings

        from fastapi.exceptions import FastAPIDeprecationWarning

        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            warnings.simplefilter("error", FastAPIDeprecationWarning)
            client = create_test_client(mocker, tmp_path)

        assert client.get("/ga4gh/wes/v1/service-info").status_code == 200

    def test_run_endpoints_answer_under_default_prefix(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000a001"
        create_run_dir(tmp_path, run_id, state="RUNNING")

        res = client.get(f"/ga4gh/wes/v1/runs/{run_id}/status")

        assert res.status_code == 200
        assert res.json() == {"run_id": run_id, "state": "RUNNING"}


# === GET /runs ===


class TestListRuns:
    def test_empty_returns_200_with_empty_list(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = create_test_client(mocker, tmp_path)
        res = client.get("/runs")
        assert res.status_code == 200
        body = res.json()
        assert body["runs"] == []
        assert body["total_runs"] == 0

    def test_with_runs_returns_run_summaries(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000001"
        create_run_dir(tmp_path, run_id)

        from sapporo.database import add_run_db
        from sapporo.factory import create_run_summary

        add_run_db(create_run_summary(run_id))

        res = client.get("/runs")
        assert res.status_code == 200
        body = res.json()
        assert len(body["runs"]) == 1
        assert body["runs"][0]["run_id"] == run_id

    def test_page_size_limits_results(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        from sapporo.database import add_run_db
        from sapporo.factory import create_run_summary

        for i in range(3):
            rid = f"aabbccdd-0000-0000-0000-00000000010{i}"
            create_run_dir(tmp_path, rid)
            add_run_db(create_run_summary(rid))

        res = client.get("/runs", params={"page_size": 2})
        assert res.status_code == 200
        body = res.json()
        assert len(body["runs"]) == 2
        assert body["total_runs"] == 3

    def test_page_token_paginates_correctly(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        from sapporo.database import add_run_db
        from sapporo.factory import create_run_summary

        for i in range(3):
            rid = f"aabbccdd-0000-0000-0000-00000000020{i}"
            create_run_dir(tmp_path, rid)
            add_run_db(create_run_summary(rid))

        res1 = client.get("/runs", params={"page_size": 2})
        body1 = res1.json()
        assert body1["next_page_token"] != ""

        res2 = client.get("/runs", params={"page_size": 2, "page_token": body1["next_page_token"]})
        body2 = res2.json()
        assert len(body2["runs"]) == 1
        assert body2["next_page_token"] == ""

        all_ids = {r["run_id"] for r in body1["runs"]} | {r["run_id"] for r in body2["runs"]}
        assert len(all_ids) == 3

    def test_sort_order_desc_returns_newest_first(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        from sapporo.database import add_run_db
        from sapporo.factory import create_run_summary

        create_run_dir(tmp_path, "aabbccdd-0000-0000-0000-000000000301", start_time="2024-01-01T00:00:00Z")
        add_run_db(create_run_summary("aabbccdd-0000-0000-0000-000000000301"))
        create_run_dir(tmp_path, "aabbccdd-0000-0000-0000-000000000302", start_time="2024-06-01T00:00:00Z")
        add_run_db(create_run_summary("aabbccdd-0000-0000-0000-000000000302"))

        res = client.get("/runs", params={"sort_order": "desc"})
        runs = res.json()["runs"]
        assert runs[0]["run_id"] == "aabbccdd-0000-0000-0000-000000000302"

    def test_filter_by_state_returns_matching_only(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        from sapporo.database import add_run_db
        from sapporo.factory import create_run_summary

        create_run_dir(tmp_path, "aabbccdd-0000-0000-0000-000000000401", state="COMPLETE")
        add_run_db(create_run_summary("aabbccdd-0000-0000-0000-000000000401"))
        create_run_dir(tmp_path, "aabbccdd-0000-0000-0000-000000000402", state="RUNNING")
        add_run_db(create_run_summary("aabbccdd-0000-0000-0000-000000000402"))

        res = client.get("/runs", params={"state": "COMPLETE"})
        runs = res.json()["runs"]
        assert len(runs) == 1
        assert runs[0]["state"] == "COMPLETE"

    def test_filter_by_tag_returns_matching_only(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        from sapporo.database import add_run_db
        from sapporo.factory import create_run_summary

        create_run_dir(tmp_path, "aabbccdd-0000-0000-0000-000000000501", tags={"project": "genomics"})
        add_run_db(create_run_summary("aabbccdd-0000-0000-0000-000000000501"))
        create_run_dir(tmp_path, "aabbccdd-0000-0000-0000-000000000502", tags={"project": "other"})
        add_run_db(create_run_summary("aabbccdd-0000-0000-0000-000000000502"))

        res = client.get("/runs", params={"tags": "project:genomics"})
        runs = res.json()["runs"]
        assert len(runs) == 1

    def test_filter_by_run_ids_returns_matching_only(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        from sapporo.database import add_run_db
        from sapporo.factory import create_run_summary

        rid1 = "aabbccdd-0000-0000-0000-000000000601"
        rid2 = "aabbccdd-0000-0000-0000-000000000602"
        create_run_dir(tmp_path, rid1)
        add_run_db(create_run_summary(rid1))
        create_run_dir(tmp_path, rid2)
        add_run_db(create_run_summary(rid2))

        res = client.get("/runs", params={"run_ids": rid1})
        runs = res.json()["runs"]
        assert len(runs) == 1
        assert runs[0]["run_id"] == rid1


class TestListRunsIndex:
    """GET /runs answers from the run index, and latest=true reads the run directories."""

    @staticmethod
    def _indexed_run(tmp_path: Path, run_id: str, state: str) -> Path:
        from sapporo.database import add_run_db
        from sapporo.factory import create_run_summary

        rd = create_run_dir(tmp_path, run_id, state=state, start_time="2024-01-15T10:30:00Z")
        add_run_db(create_run_summary(run_id))
        return rd

    @staticmethod
    def _finish(rd: Path, state: str = "COMPLETE") -> None:
        from sapporo.config import RUN_DIR_STRUCTURE

        rd.joinpath(RUN_DIR_STRUCTURE["end_time"]).write_text("2024-01-15T10:35:00Z", encoding="utf-8")
        rd.joinpath(RUN_DIR_STRUCTURE["state"]).write_text(state, encoding="utf-8")

    def test_last_page_has_empty_next_page_token(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = create_test_client(mocker, tmp_path)

        body = client.get("/runs").json()

        assert body["next_page_token"] == ""

    def test_running_run_has_no_end_time_key(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        self._indexed_run(tmp_path, "aabbccdd-0000-0000-0000-00000000b001", "RUNNING")

        runs = client.get("/runs").json()["runs"]

        assert runs == [
            {
                "run_id": "aabbccdd-0000-0000-0000-00000000b001",
                "state": "RUNNING",
                "start_time": "2024-01-15T10:30:00Z",
                "tags": {},
            }
        ]

    def test_default_returns_indexed_state(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        rd = self._indexed_run(tmp_path, "aabbccdd-0000-0000-0000-00000000b002", "RUNNING")
        self._finish(rd)

        runs = client.get("/runs").json()["runs"]

        assert [r["state"] for r in runs] == ["RUNNING"]

    def test_latest_true_returns_run_directory_state_and_updates_index(
        self, mocker: "MockerFixture", tmp_path: Path
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        rd = self._indexed_run(tmp_path, "aabbccdd-0000-0000-0000-00000000b003", "RUNNING")
        self._finish(rd)

        latest = client.get("/runs", params={"latest": "true"}).json()["runs"]
        indexed = client.get("/runs").json()["runs"]

        assert [r["state"] for r in latest] == ["COMPLETE"]
        assert indexed == latest
        assert client.get("/service-info").json()["system_state_counts"]["COMPLETE"] == 1

    def test_latest_true_with_state_filter_never_returns_another_state(
        self, mocker: "MockerFixture", tmp_path: Path
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        rd = self._indexed_run(tmp_path, "aabbccdd-0000-0000-0000-00000000b004", "RUNNING")
        self._indexed_run(tmp_path, "aabbccdd-0000-0000-0000-00000000b005", "RUNNING")
        self._finish(rd)

        body = client.get("/runs", params={"latest": "true", "state": "RUNNING"}).json()

        assert [r["run_id"] for r in body["runs"]] == ["aabbccdd-0000-0000-0000-00000000b005"]
        assert {r["state"] for r in body["runs"]} == {"RUNNING"}
        assert body["total_runs"] == 1

    @pytest.mark.parametrize("path", ["/runs/{run_id}", "/runs/{run_id}/status"])
    def test_reading_a_run_by_id_updates_index(self, mocker: "MockerFixture", tmp_path: Path, path: str) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000b006"
        rd = self._indexed_run(tmp_path, run_id, "RUNNING")
        self._finish(rd)

        assert client.get(path.format(run_id=run_id)).json()["state"] == "COMPLETE"

        counts = client.get("/service-info").json()["system_state_counts"]
        assert (counts["RUNNING"], counts["COMPLETE"]) == (0, 1)
        assert client.get("/runs", params={"state": "RUNNING"}).json()["runs"] == []
        completed = client.get("/runs", params={"state": "COMPLETE"}).json()["runs"]
        assert completed == [
            {
                "run_id": run_id,
                "state": "COMPLETE",
                "start_time": "2024-01-15T10:30:00Z",
                "end_time": "2024-01-15T10:35:00Z",
                "tags": {},
            }
        ]

    def test_reading_a_run_by_id_indexes_a_run_that_overwrote_a_terminal_state(
        self, mocker: "MockerFixture", tmp_path: Path
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000b007"
        rd = self._indexed_run(tmp_path, run_id, "SYSTEM_ERROR")
        self._finish(rd)

        client.get(f"/runs/{run_id}/status")

        counts = client.get("/service-info").json()["system_state_counts"]
        assert (counts["SYSTEM_ERROR"], counts["COMPLETE"]) == (0, 1)

    def test_reading_a_run_by_id_succeeds_when_index_update_fails(
        self, mocker: "MockerFixture", tmp_path: Path
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000b008"
        rd = self._indexed_run(tmp_path, run_id, "RUNNING")
        self._finish(rd)
        mocker.patch("sapporo.database.sync_run_db", side_effect=RuntimeError("index is broken"))

        res = client.get(f"/runs/{run_id}/status")

        assert res.status_code == 200
        assert res.json()["state"] == "COMPLETE"


# === POST /runs ===


class TestRunWorkflow:
    def test_form_data_returns_201_with_run_id(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = _post_run_form(client)
        assert res.status_code == 200
        body = res.json()
        assert "run_id" in body
        assert isinstance(body["run_id"], str)

    def test_json_body_returns_201_with_run_id(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = _post_run_json(client)
        assert res.status_code == 200
        body = res.json()
        assert "run_id" in body

    def test_missing_required_field_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        # Form data without workflow_type → empty string → validator rejects
        res = client.post(
            "/runs",
            data={
                "workflow_type_version": "v1.0",
                "workflow_engine": "cwltool",
                "workflow_url": "https://example.com/wf.cwl",
            },
        )
        assert res.status_code == 400

    def test_invalid_workflow_type_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = _post_run_form(client, workflow_type="INVALID_TYPE")
        assert res.status_code == 400

    @pytest.mark.parametrize("as_json", [False, True])
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("workflow_type_version", "999.999"),
            ("workflow_type_version", "1.0"),
            ("workflow_engine_version", "999"),
        ],
    )
    def test_version_that_service_info_does_not_list_returns_400_and_creates_no_run(
        self, mocker: "MockerFixture", tmp_path: Path, as_json: bool, field: str, value: str
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        res = _post_run_json(client, **{field: value}) if as_json else _post_run_form(client, **{field: value})

        assert res.status_code == 400
        assert res.json()["status_code"] == 400
        assert f"Invalid {field}: {value}" in res.json()["msg"]
        assert wes_schema_errors("ErrorResponse", res.json()) == []
        assert not list(tmp_path.glob("*/*/run_request.json"))

    @pytest.mark.parametrize("as_json", [False, True])
    def test_every_version_that_service_info_lists_is_accepted(
        self, mocker: "MockerFixture", tmp_path: Path, as_json: bool
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        service_info = client.get("/service-info").json()
        requests = [
            {
                "workflow_type": wf_type,
                "workflow_type_version": version,
                "workflow_engine": service_info["default_workflow_engines"][wf_type],
            }
            for wf_type, versions in service_info["workflow_type_versions"].items()
            for version in versions["workflow_type_version"]
        ] + [
            {"workflow_engine": wf_engine, "workflow_engine_version": version}
            for wf_engine, versions in service_info["workflow_engine_versions"].items()
            for version in versions["workflow_engine_version"]
        ]

        assert requests
        for request in requests:
            res = _post_run_json(client, **request) if as_json else _post_run_form(client, **request)
            assert res.status_code == 200, (request, res.json())

    @pytest.mark.parametrize("as_json", [False, True])
    def test_without_workflow_engine_uses_default_engine_of_type(
        self, mocker: "MockerFixture", tmp_path: Path, as_json: bool
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        request = {"workflow_type": "WDL", "workflow_type_version": "1.0", "workflow_url": "https://example.com/wf.wdl"}

        res = client.post("/runs", json=request) if as_json else client.post("/runs", data=request)

        assert res.status_code == 200
        run_id = res.json()["run_id"]
        assert client.get(f"/runs/{run_id}").json()["request"]["workflow_engine"] == "cromwell"
        run_request = json.loads((tmp_path / run_id[:2] / run_id / "run_request.json").read_text(encoding="utf-8"))
        assert run_request["workflow_engine"] == "cromwell"

    def test_workflow_engine_version_without_workflow_engine_returns_400(
        self, mocker: "MockerFixture", tmp_path: Path
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        res = client.post(
            "/runs",
            data={
                "workflow_type": "CWL",
                "workflow_type_version": "v1.0",
                "workflow_url": "https://example.com/wf.cwl",
                "workflow_engine_version": "3.1",
            },
        )

        assert res.status_code == 400
        assert "workflow_engine" in res.json()["msg"]

    def test_without_workflow_engine_and_without_default_engine_returns_400(
        self, mocker: "MockerFixture", tmp_path: Path
    ) -> None:
        from sapporo.config import AppConfig

        si_path = tmp_path / "service_info.json"
        si_path.write_text(
            json.dumps(
                {
                    "workflow_type_versions": {"CWL": {"workflow_type_version": ["v1.0"]}},
                    "workflow_engine_versions": {"cwltool": {"workflow_engine_version": ["3.1"]}},
                }
            ),
            encoding="utf-8",
        )
        mocker.patch("sapporo.routers.post_run_task")
        (tmp_path / "runs").mkdir()
        client = create_test_client(mocker, tmp_path / "runs", AppConfig(service_info=si_path))

        res = client.post(
            "/runs",
            data={
                "workflow_type": "CWL",
                "workflow_type_version": "v1.0",
                "workflow_url": "https://example.com/wf.cwl",
            },
        )

        assert res.status_code == 400
        assert "workflow_engine" in res.json()["msg"]
        assert not list((tmp_path / "runs").glob("*/*/run_request.json"))

    def test_json_body_with_dict_fields_returns_201(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = _post_run_json(
            client,
            workflow_params={"input": "file.txt"},
            tags={"project": "test"},
            workflow_engine_parameters={"--debug": "true"},
        )
        assert res.status_code == 200
        body = res.json()
        assert "run_id" in body

    def test_json_body_without_workflow_url_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = client.post(
            "/runs",
            json={
                "workflow_type": "CWL",
                "workflow_type_version": "v1.0",
                "workflow_engine": "cwltool",
            },
        )
        assert res.status_code == 400
        assert "workflow_url" in res.json()["msg"]

    def test_json_body_without_workflow_type_version_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = client.post(
            "/runs",
            json={
                "workflow_type": "CWL",
                "workflow_engine": "cwltool",
                "workflow_url": "https://example.com/wf.cwl",
            },
        )
        assert res.status_code == 400
        assert "workflow_type_version" in res.json()["msg"]

    def test_json_body_with_ftp_attachment_obj_url_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = _post_run_json(
            client, workflow_attachment_obj=[{"file_name": "a.txt", "file_url": "ftp://example.com/a.txt"}]
        )
        assert res.status_code == 400
        assert "file_url" in res.json()["msg"]

    def test_form_with_file_attachment_obj_url_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = _post_run_form(
            client, workflow_attachment_obj=json.dumps([{"file_name": "a.txt", "file_url": "file:///etc/hostname"}])
        )
        assert res.status_code == 400
        assert "file_url" in res.json()["msg"]

    def test_malformed_json_body_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = client.post("/runs", content=b"{not json", headers={"content-type": "application/json"})
        assert res.status_code == 400

    def test_json_body_that_is_a_list_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = client.post("/runs", json=[1, 2])
        assert res.status_code == 400

    def test_json_body_with_list_workflow_params_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = _post_run_json(client, workflow_params=[1])
        assert res.status_code == 400

    def test_form_tags_with_non_string_values_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = _post_run_form(client, tags='{"a": 1}')
        assert res.status_code == 400

    def test_attachments_with_conflicting_names_return_400_and_leave_no_run_dir(
        self, mocker: "MockerFixture", tmp_path: Path
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = client.post(
            "/runs",
            data={
                "workflow_type": "CWL",
                "workflow_type_version": "v1.0",
                "workflow_engine": "cwltool",
                "workflow_url": "https://example.com/wf.cwl",
            },
            files=[("workflow_attachment", ("a", b"file")), ("workflow_attachment", ("a/b", b"nested"))],
        )
        assert res.status_code == 400
        assert list(tmp_path.glob("*/*/")) == []

    def test_invalid_json_params_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        """Verify that invalid JSON in workflow_params returns 400.

        validate_run_request catches JSONDecodeError from json.loads
        and raises HTTPException with status 400.
        """
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = _post_run_form(client, workflow_params="not-valid-json{{{")
        assert res.status_code == 400


# === GET /runs/{run_id} ===


class TestGetRunLog:
    def test_symlinked_log_is_left_out(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.config import RUN_DIR_STRUCTURE

        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000703"
        rd = create_run_dir(tmp_path, run_id, stdout_content="real", stderr_content="err")
        secret = tmp_path / "secret.txt"
        secret.write_text("secret", encoding="utf-8")
        stdout = rd / RUN_DIR_STRUCTURE["stdout"]
        stdout.unlink()
        stdout.symlink_to(secret)

        res = client.get(f"/runs/{run_id}")

        assert res.status_code == 200
        assert "stdout" not in res.json()["run_log"]
        assert res.json()["run_log"]["stderr"].endswith(f"/runs/{run_id}/logs/stderr")
        assert "secret" not in res.text

    def test_stdout_and_stderr_are_urls_under_base_url(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.config import AppConfig

        client = create_test_client(mocker, tmp_path, AppConfig(base_url="https://wes.example.org/api"))
        run_id = "aabbccdd-0000-0000-0000-000000000710"
        create_run_dir(tmp_path, run_id, stdout_content="engine output", stderr_content="engine error")

        res = client.get(f"/runs/{run_id}")

        assert res.status_code == 200
        run_log = res.json()["run_log"]
        assert run_log["stdout"] == f"https://wes.example.org/api/runs/{run_id}/logs/stdout"
        assert run_log["stderr"] == f"https://wes.example.org/api/runs/{run_id}/logs/stderr"
        assert "engine output" not in res.text
        assert "engine error" not in res.text

    @pytest.mark.parametrize("url_prefix", ["/ga4gh/wes/v1", "/sapporo/api", ""])
    def test_stdout_and_stderr_urls_return_the_logs(
        self, mocker: "MockerFixture", tmp_path: Path, url_prefix: str
    ) -> None:
        from sapporo.config import AppConfig

        client = create_test_client(mocker, tmp_path, AppConfig(url_prefix=url_prefix))
        run_id = "aabbccdd-0000-0000-0000-000000000711"
        create_run_dir(tmp_path, run_id, stdout_content="engine output\n", stderr_content="engine error\n")

        run_log = client.get(f"/runs/{run_id}").json()["run_log"]
        stdout = client.get(urlsplit(run_log["stdout"]).path)
        stderr = client.get(urlsplit(run_log["stderr"]).path)

        assert urlsplit(run_log["stdout"]).path == f"{url_prefix}/runs/{run_id}/logs/stdout"
        assert (stdout.status_code, stdout.text) == (200, "engine output\n")
        assert (stderr.status_code, stderr.text) == (200, "engine error\n")

    def test_run_without_log_files_has_no_stdout_and_stderr_keys(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000712"
        create_run_dir(tmp_path, run_id, state="QUEUED")

        run_log = client.get(f"/runs/{run_id}").json()["run_log"]

        assert "stdout" not in run_log
        assert "stderr" not in run_log

    def test_empty_log_file_has_url(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000713"
        create_run_dir(tmp_path, run_id, state="RUNNING", stdout_content="", stderr_content="")

        run_log = client.get(f"/runs/{run_id}").json()["run_log"]

        assert run_log["stdout"].endswith(f"/runs/{run_id}/logs/stdout")
        assert run_log["stderr"].endswith(f"/runs/{run_id}/logs/stderr")

    def test_running_run_has_no_key_for_a_field_without_value(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000704"
        create_run_dir(tmp_path, run_id, state="RUNNING", start_time="2024-01-15T10:30:00Z")

        body = client.get(f"/runs/{run_id}").json()

        assert set(body) == {"run_id", "request", "state", "run_log"}
        assert body["run_log"] == {"start_time": "2024-01-15T10:30:00Z", "system_logs": []}
        assert set(body["request"]) == {
            "workflow_params",
            "workflow_type",
            "workflow_type_version",
            "tags",
            "workflow_engine",
            "workflow_url",
        }

    def test_null_inside_workflow_params_is_kept(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        params = {"optional_input": None, "nested": {"a": None}, "items": [None, 1]}

        run_id = _post_run_json(client, workflow_params=params).json()["run_id"]

        assert client.get(f"/runs/{run_id}").json()["request"]["workflow_params"] == params

    def test_outputs_is_object_keyed_by_file_path(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000705"
        url = f"http://localhost:1122/runs/{run_id}/outputs"
        create_run_dir(
            tmp_path,
            run_id,
            outputs_json=[
                {"file_name": "hello.txt", "file_url": f"{url}/hello.txt"},
                {"file_name": "qc/a b.html", "file_url": f"{url}/qc/a%20b.html"},
            ],
        )

        body = client.get(f"/runs/{run_id}").json()

        assert body["outputs"] == {
            "hello.txt": {"class": "File", "location": f"{url}/hello.txt", "basename": "hello.txt"},
            "qc/a b.html": {"class": "File", "location": f"{url}/qc/a%20b.html", "basename": "a b.html"},
        }

    def test_finished_run_without_output_files_has_empty_outputs(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000706"
        create_run_dir(tmp_path, run_id, outputs_json=[])

        assert client.get(f"/runs/{run_id}").json()["outputs"] == {}

    @pytest.mark.parametrize(
        ("written", "expected"),
        [
            ("2024-01-15T10:35:00", "2024-01-15T10:35:00Z"),
            ("2024-01-15T10:35:00Z", "2024-01-15T10:35:00Z"),
            ("2024-01-15T19:35:00+09:00", "2024-01-15T19:35:00+09:00"),
        ],
    )
    def test_times_always_have_utc_offset(
        self, mocker: "MockerFixture", tmp_path: Path, written: str, expected: str
    ) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000707"
        create_run_dir(tmp_path, run_id, start_time=written, end_time=written)

        run_log = client.get(f"/runs/{run_id}").json()["run_log"]

        assert (run_log["start_time"], run_log["end_time"]) == (expected, expected)

    @pytest.mark.parametrize("run_id", ["does-not-exist", "1234", "aabbccdd-0000-0000-0000-00000000070g"])
    def test_run_id_that_is_not_a_uuid_returns_404(self, mocker: "MockerFixture", tmp_path: Path, run_id: str) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        res = client.get(f"/runs/{run_id}")

        assert res.status_code == 404
        assert res.json() == {"msg": f"Run ID {run_id} not found.", "status_code": 404}

    def test_existing_run_returns_200(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000701"
        create_run_dir(tmp_path, run_id)

        res = client.get(f"/runs/{run_id}")
        assert res.status_code == 200

    def test_nonexistent_run_returns_404(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = client.get("/runs/00000000-0000-0000-0000-ffffffffffff")
        assert res.status_code == 404

    def test_contains_run_request_and_state(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000702"
        create_run_dir(tmp_path, run_id, state="COMPLETE")

        res = client.get(f"/runs/{run_id}")
        body = res.json()
        assert body["state"] == "COMPLETE"
        assert body["request"] is not None
        assert body["request"]["workflow_type"] == "CWL"


# === GET /runs/{run_id}/status ===


class TestGetRunStatus:
    def test_returns_200_with_state(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000801"
        create_run_dir(tmp_path, run_id, state="RUNNING")

        res = client.get(f"/runs/{run_id}/status")
        assert res.status_code == 200
        body = res.json()
        assert body["state"] == "RUNNING"
        assert body["run_id"] == run_id

    def test_nonexistent_run_returns_404(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = client.get("/runs/00000000-0000-0000-0000-ffffffffffff/status")
        assert res.status_code == 404


# === GET /runs/{run_id}/tasks ===


class TestListTasks:
    def test_existing_run_returns_200_with_empty_task_logs(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000901"
        create_run_dir(tmp_path, run_id)

        res = client.get(f"/runs/{run_id}/tasks", params={"page_size": 10, "page_token": "abc"})

        assert res.status_code == 200
        assert res.json() == {"task_logs": [], "next_page_token": ""}

    @pytest.mark.parametrize("run_id", ["00000000-0000-0000-0000-ffffffffffff", "some-run-id"])
    def test_nonexistent_run_returns_404(self, mocker: "MockerFixture", tmp_path: Path, run_id: str) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        res = client.get(f"/runs/{run_id}/tasks")

        assert res.status_code == 404
        assert "Run ID" in res.json()["msg"]

    def test_get_task_of_existing_run_returns_404_for_the_task(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000000902"
        create_run_dir(tmp_path, run_id)

        res = client.get(f"/runs/{run_id}/tasks/some-task-id")

        assert res.status_code == 404
        assert res.json() == {"msg": "Task ID some-task-id not found.", "status_code": 404}

    def test_get_task_of_nonexistent_run_returns_404_for_the_run(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        res = client.get("/runs/some-run-id/tasks/some-task-id")

        assert res.status_code == 404
        assert "Run ID" in res.json()["msg"]

    @pytest.mark.parametrize("suffix", ["/tasks", "/tasks/some-task-id"])
    def test_auth_enabled_without_token_returns_401(self, auth_env: tuple[TestClient, Path], suffix: str) -> None:
        client, run_dir = auth_env
        run_id = "aabbccdd-0000-0000-0000-000000000903"
        create_run_dir(run_dir, run_id, username="test-user")

        res = client.get(f"/runs/{run_id}{suffix}")

        assert res.status_code == 401

    def test_auth_enabled_other_users_run_returns_403(self, auth_env: tuple[TestClient, Path]) -> None:
        client, run_dir = auth_env
        run_id = "aabbccdd-0000-0000-0000-000000000904"
        create_run_dir(run_dir, run_id, username="another-user")
        headers = {"Authorization": f"Bearer {_get_auth_token(client)}"}

        res = client.get(f"/runs/{run_id}/tasks", headers=headers)

        assert res.status_code == 403


# === POST /runs/{run_id}/cancel ===


class TestCancelRun:
    def test_returns_200_with_run_id(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001001"
        create_run_dir(tmp_path, run_id, state="RUNNING")

        res = client.post(f"/runs/{run_id}/cancel")
        assert res.status_code == 200
        assert res.json()["run_id"] == run_id

    def test_nonexistent_run_returns_404(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = client.post("/runs/00000000-0000-0000-0000-ffffffffffff/cancel")
        assert res.status_code == 404


# === DELETE /runs/{run_id} ===


class TestDeleteRun:
    def test_returns_200_with_run_id(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001101"
        create_run_dir(tmp_path, run_id)

        res = client.delete(f"/runs/{run_id}")
        assert res.status_code == 200
        assert res.json()["run_id"] == run_id

    def test_nonexistent_run_returns_404(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = client.delete("/runs/00000000-0000-0000-0000-ffffffffffff")
        assert res.status_code == 404


# === DELETE /runs (bulk) ===


class TestDeleteRuns:
    def test_returns_200_with_deleted_ids(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        rid1 = "aabbccdd-0000-0000-0000-000000001201"
        rid2 = "aabbccdd-0000-0000-0000-000000001202"
        create_run_dir(tmp_path, rid1)
        create_run_dir(tmp_path, rid2)

        res = client.delete("/runs", params={"run_ids": [rid1, rid2]})
        assert res.status_code == 200
        assert set(res.json()["run_ids"]) == {rid1, rid2}

    def test_nonexistent_ids_returns_404(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = client.delete("/runs", params={"run_ids": ["00000000-0000-0000-0000-ffffffffffff"]})
        assert res.status_code == 404

    def test_empty_ids_returns_422(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        # FastAPI requires the query parameter, sending none triggers 422
        res = client.delete("/runs")
        assert res.status_code in (400, 422)


# === GET /executable-workflows ===


class TestListExecutableWorkflows:
    def test_returns_200(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = create_test_client(mocker, tmp_path)
        res = client.get("/executable-workflows")
        assert res.status_code == 200
        body = res.json()
        assert "workflows" in body

    def test_with_custom_file_returns_custom_workflows(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.config import AppConfig

        ew_path = tmp_path / "custom_ew.json"
        ew_path.write_text(
            json.dumps({"workflows": ["https://example.com/custom.cwl"]}),
            encoding="utf-8",
        )
        config = AppConfig(run_dir=tmp_path, executable_workflows=ew_path)
        client = create_test_client(mocker, tmp_path, app_config=config)

        res = client.get("/executable-workflows")
        body = res.json()
        assert body["workflows"] == ["https://example.com/custom.cwl"]


class TestRunWorkflowAllowlist:
    def _allowlist_client(self, mocker: "MockerFixture", tmp_path: Path) -> Any:
        from unittest.mock import AsyncMock

        from sapporo.config import AppConfig

        ew_path = tmp_path / "ew.json"
        ew_path.write_text(json.dumps({"workflows": ["https://example.com/wf.cwl"]}), encoding="utf-8")
        mocker.patch("sapporo.routers.post_run_task", new=AsyncMock())
        return create_test_client(
            mocker, tmp_path, app_config=AppConfig(run_dir=tmp_path, executable_workflows=ew_path)
        )

    def test_engine_parameters_are_rejected(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = self._allowlist_client(mocker, tmp_path)

        res = client.post(
            "/runs",
            json={
                "workflow_type": "CWL",
                "workflow_type_version": "v1.0",
                "workflow_engine": "cwltool",
                "workflow_url": "https://example.com/wf.cwl",
                "workflow_engine_parameters": {"--debug": "true"},
            },
        )

        assert res.status_code == 400
        assert "workflow_engine_parameters" in res.text

    def test_registered_workflow_without_engine_parameters_is_accepted(
        self, mocker: "MockerFixture", tmp_path: Path
    ) -> None:
        client = self._allowlist_client(mocker, tmp_path)

        res = client.post(
            "/runs",
            json={
                "workflow_type": "CWL",
                "workflow_type_version": "v1.0",
                "workflow_engine": "cwltool",
                "workflow_url": "https://example.com/wf.cwl",
            },
        )

        assert res.status_code == 200
        assert "run_id" in res.json()


# === GET /runs/{run_id}/outputs ===


class TestGetRunOutputs:
    def test_list_returns_200_with_outputs(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001401"
        rd = create_run_dir(tmp_path, run_id)

        from sapporo.config import RUN_DIR_STRUCTURE

        outputs_file = [{"file_name": "sub/out.txt", "file_url": "http://localhost/sub/out.txt"}]
        rd.joinpath(RUN_DIR_STRUCTURE["outputs"]).write_text(json.dumps(outputs_file), encoding="utf-8")

        res = client.get(f"/runs/{run_id}/outputs")
        assert res.status_code == 200
        assert res.json() == {
            "outputs": {
                "sub/out.txt": {"class": "File", "location": "http://localhost/sub/out.txt", "basename": "out.txt"}
            }
        }

    def test_list_without_outputs_json_returns_empty_object(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001410"
        create_run_dir(tmp_path, run_id, state="RUNNING")

        res = client.get(f"/runs/{run_id}/outputs")

        assert res.status_code == 200
        assert res.json() == {"outputs": {}}

    def test_download_true_returns_zip_stream(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001402"
        rd = create_run_dir(tmp_path, run_id)

        from sapporo.config import RUN_DIR_STRUCTURE

        outputs_dir = rd / RUN_DIR_STRUCTURE["outputs_dir"]
        (outputs_dir / "result.txt").write_text("hello", encoding="utf-8")

        res = client.get(f"/runs/{run_id}/outputs", params={"download": "true"})
        assert res.status_code == 200
        assert res.headers["content-type"] == "application/zip"

    def test_file_returns_file_content(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001403"
        rd = create_run_dir(tmp_path, run_id)

        from sapporo.config import RUN_DIR_STRUCTURE

        outputs_dir = rd / RUN_DIR_STRUCTURE["outputs_dir"]
        (outputs_dir / "result.txt").write_text("file-content-here", encoding="utf-8")

        res = client.get(f"/runs/{run_id}/outputs/result.txt")
        assert res.status_code == 200
        assert res.text == "file-content-here"

    def test_nonexistent_path_returns_404(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001404"
        create_run_dir(tmp_path, run_id)

        res = client.get(f"/runs/{run_id}/outputs/nonexistent.txt")
        assert res.status_code == 404

    def test_directory_path_returns_404(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001406"
        rd = create_run_dir(tmp_path, run_id)

        from sapporo.config import RUN_DIR_STRUCTURE

        (rd / RUN_DIR_STRUCTURE["outputs_dir"] / "subdir").mkdir()

        res = client.get(f"/runs/{run_id}/outputs/subdir")
        assert res.status_code == 404

    def test_download_without_outputs_dir_returns_404(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001407"
        rd = create_run_dir(tmp_path, run_id)

        from sapporo.config import RUN_DIR_STRUCTURE

        (rd / RUN_DIR_STRUCTURE["outputs_dir"]).rmdir()

        res = client.get(f"/runs/{run_id}/outputs", params={"download": "true"})
        assert res.status_code == 404

    def test_file_name_with_plus_is_served_as_is(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001408"
        rd = create_run_dir(tmp_path, run_id)

        from sapporo.config import RUN_DIR_STRUCTURE

        outputs_dir = rd / RUN_DIR_STRUCTURE["outputs_dir"]
        (outputs_dir / "a+b.txt").write_text("plus", encoding="utf-8")
        (outputs_dir / "ab.txt").write_text("plain", encoding="utf-8")

        res = client.get(f"/runs/{run_id}/outputs/a%2Bb.txt")
        assert res.status_code == 200
        assert res.text == "plus"

    def test_file_name_with_spaces_and_parentheses_is_served(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from urllib.parse import quote

        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001409"
        rd = create_run_dir(tmp_path, run_id)

        from sapporo.config import RUN_DIR_STRUCTURE

        name = "my report (1).html"
        (rd / RUN_DIR_STRUCTURE["outputs_dir"] / name).write_text("<p>hi</p>", encoding="utf-8")

        res = client.get(f"/runs/{run_id}/outputs/{quote(name)}")
        assert res.status_code == 200
        assert res.text == "<p>hi</p>"

    def test_dotdot_segment_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000140a"
        create_run_dir(tmp_path, run_id)

        res = client.get(f"/runs/{run_id}/outputs/%2e%2e/state.txt")
        assert res.status_code == 400

    def test_symlink_inside_run_dir_is_served(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-00000000140b"
        rd = create_run_dir(tmp_path, run_id)

        from sapporo.config import RUN_DIR_STRUCTURE

        work_file = rd / RUN_DIR_STRUCTURE["exe_dir"] / "work" / "data.txt"
        work_file.parent.mkdir(parents=True)
        work_file.write_text("published by symlink", encoding="utf-8")
        (rd / RUN_DIR_STRUCTURE["outputs_dir"] / "data.txt").symlink_to(work_file)

        res = client.get(f"/runs/{run_id}/outputs/data.txt")
        assert res.status_code == 200
        assert res.text == "published by symlink"

    def test_symlink_outside_outputs_dir_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001405"
        rd = create_run_dir(tmp_path, run_id)

        from sapporo.config import RUN_DIR_STRUCTURE

        # Create a file outside the outputs directory
        secret_file = tmp_path / "secret.txt"
        secret_file.write_text("secret-data", encoding="utf-8")

        # Create a symlink inside outputs that points outside
        outputs_dir = rd / RUN_DIR_STRUCTURE["outputs_dir"]
        symlink_path = outputs_dir / "evil_link.txt"
        symlink_path.symlink_to(secret_file)

        res = client.get(f"/runs/{run_id}/outputs/evil_link.txt")
        assert res.status_code == 400


# === GET /runs/{run_id}/ro-crate ===


class TestGetRunRoCrate:
    def test_returns_json_ld(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001501"
        rd = create_run_dir(tmp_path, run_id)

        from sapporo.config import RUN_DIR_STRUCTURE

        ro_crate = {"@context": "https://w3id.org/ro/crate/1.1/context", "@graph": []}
        rd.joinpath(RUN_DIR_STRUCTURE["ro_crate"]).write_text(json.dumps(ro_crate), encoding="utf-8")

        res = client.get(f"/runs/{run_id}/ro-crate")
        assert res.status_code == 200
        assert "application/ld+json" in res.headers["content-type"]
        assert res.json()["@context"] == "https://w3id.org/ro/crate/1.1/context"

    def test_missing_metadata_returns_404(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        """Verify that missing ro-crate metadata returns 404.

        When ro-crate-metadata.json is absent, create_ro_crate_response
        raises a 404 Not Found error.
        """
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        run_id = "aabbccdd-0000-0000-0000-000000001502"
        create_run_dir(tmp_path, run_id)

        res = client.get(f"/runs/{run_id}/ro-crate")
        assert res.status_code == 404


# === POST /token, GET /me ===


class TestAuthEndpoints:
    def _create_auth_client(self, mocker: "MockerFixture", tmp_path: Path) -> TestClient:
        """Create a test client with sapporo auth config on disk.

        Note: auth_depends_factory() was already evaluated at import time with
        auth_enabled=False, so endpoint dependencies remain Depends(lambda: None).
        This client is suitable for testing /token (which reads config at runtime)
        and /me with auth disabled (returns 400).
        """
        from sapporo.config import AppConfig

        auth_dict = default_auth_config_dict()
        auth_dict["auth_enabled"] = True
        ac_path = write_auth_config(tmp_path, auth_dict)
        config = AppConfig(run_dir=tmp_path, auth_config=ac_path)
        mocker.patch("sapporo.routers.post_run_task")
        mocker.patch("sapporo.routers.cancel_run_task")
        mocker.patch("sapporo.routers.delete_run_task")
        mocker.patch("sapporo.routers.bulk_delete_run_tasks")
        return create_test_client(mocker, tmp_path, app_config=config)

    def test_create_token_valid_credentials_returns_token(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = self._create_auth_client(mocker, tmp_path)
        res = client.post(
            "/token",
            data={"username": "test-user", "password": "sapporo-test-password"},
        )
        assert res.status_code == 200
        body = res.json()
        assert "access_token" in body
        assert body["token_type"] == "bearer"

    def test_create_token_invalid_credentials_returns_401(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = self._create_auth_client(mocker, tmp_path)
        res = client.post(
            "/token",
            data={"username": "test-user", "password": "wrong-password"},
        )
        assert res.status_code == 401

    def test_get_me_with_valid_token_returns_username(self, auth_env: tuple[TestClient, Path]) -> None:
        client, _ = auth_env
        token = _get_auth_token(client)
        res = client.get("/me", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 200
        assert res.json()["username"] == "test-user"

    def test_get_me_without_auth_returns_400(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        # Auth disabled client — token dependency always returns None
        client = _client_with_mock_run_tasks(mocker, tmp_path)
        res = client.get("/me")
        assert res.status_code == 400

    def test_create_token_without_auth_returns_400_even_with_valid_credentials(
        self, mocker: "MockerFixture", tmp_path: Path
    ) -> None:
        from sapporo.config import AppConfig

        auth_dict = default_auth_config_dict()
        auth_dict["auth_enabled"] = False
        config = AppConfig(run_dir=tmp_path, auth_config=write_auth_config(tmp_path, auth_dict))
        client = create_test_client(mocker, tmp_path, app_config=config)
        res = client.post(
            "/token",
            data={"username": "test-user", "password": "sapporo-test-password"},
        )
        assert res.status_code == 400
        assert res.json()["msg"] == "Authentication is not enabled."


# === Auth cross-cutting tests ===


class TestAuthCrossCutting:
    def test_endpoint_with_auth_enabled_no_token_returns_401(self, auth_env: tuple[TestClient, Path]) -> None:
        client, _ = auth_env
        res = client.get("/runs")
        assert res.status_code == 401

    def test_endpoint_with_auth_enabled_valid_token_returns_200(self, auth_env: tuple[TestClient, Path]) -> None:
        client, _ = auth_env
        token = _get_auth_token(client)
        res = client.get("/runs", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 200

    def test_endpoint_with_auth_enabled_filters_runs_by_username(self, auth_env: tuple[TestClient, Path]) -> None:
        client, run_dir = auth_env
        token = _get_auth_token(client)

        from sapporo.database import add_run_db
        from sapporo.factory import create_run_summary

        rid_owned = "aabbccdd-0000-0000-0000-000000001801"
        create_run_dir(run_dir, rid_owned, username="test-user")
        add_run_db(create_run_summary(rid_owned), username="test-user")

        rid_other = "aabbccdd-0000-0000-0000-000000001802"
        create_run_dir(run_dir, rid_other, username="other-user")
        add_run_db(create_run_summary(rid_other), username="other-user")

        res = client.get("/runs", headers={"Authorization": f"Bearer {token}"})
        runs = res.json()["runs"]
        run_ids = {r["run_id"] for r in runs}
        assert rid_owned in run_ids
        assert rid_other not in run_ids

    def test_endpoint_without_auth_returns_all_runs(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        client = _client_with_mock_run_tasks(mocker, tmp_path)

        from sapporo.database import add_run_db
        from sapporo.factory import create_run_summary

        rid1 = "aabbccdd-0000-0000-0000-000000001901"
        rid2 = "aabbccdd-0000-0000-0000-000000001902"
        create_run_dir(tmp_path, rid1, username="alice")
        add_run_db(create_run_summary(rid1), username="alice")
        create_run_dir(tmp_path, rid2, username="bob")
        add_run_db(create_run_summary(rid2), username="bob")

        res = client.get("/runs")
        runs = res.json()["runs"]
        run_ids = {r["run_id"] for r in runs}
        assert rid1 in run_ids
        assert rid2 in run_ids


# === GET /service-info: token is optional, cached service info is not mutated ===


class TestServiceInfoAuth:
    def test_with_auth_enabled_and_no_token_returns_200(self, auth_env: tuple[TestClient, Path]) -> None:
        client, _ = auth_env

        res = client.get("/service-info")

        assert res.status_code == 200
        assert "system_state_counts" in res.json()

    def test_counts_do_not_leak_into_cached_service_info(self, mocker: "MockerFixture", tmp_path: Path) -> None:
        from sapporo.factory import create_service_info

        client = _client_with_mock_run_tasks(mocker, tmp_path)
        create_run_dir(tmp_path, "aabbccdd-0000-0000-0000-000000001501", state="COMPLETE")

        from sapporo.database import init_db

        init_db()
        res = client.get("/service-info")

        assert res.status_code == 200
        assert res.json()["system_state_counts"]["COMPLETE"] == 1
        assert create_service_info().system_state_counts == {}
