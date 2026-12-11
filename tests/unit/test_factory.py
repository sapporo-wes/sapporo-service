import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

from sapporo.config import RUN_DIR_STRUCTURE
from sapporo.factory import create_executable_wfs, create_service_info
from sapporo.schemas import State

from .conftest import mock_get_config

# === create_service_info ===


def test_create_service_info_reads_file_and_returns_service_info(mocker: "MockerFixture", tmp_path: Path) -> None:
    service_info_data = {
        "workflow_type_versions": {"CWL": {"workflow_type_version": ["v1.0"]}},
        "workflow_engine_versions": {"cwltool": {"workflow_engine_version": ["3.1"]}},
    }
    service_info_path = tmp_path.joinpath("service_info.json")
    service_info_path.write_text(json.dumps(service_info_data), encoding="utf-8")

    from sapporo.config import AppConfig

    app_config = AppConfig(service_info=service_info_path)
    mock_get_config(mocker, app_config)

    result = create_service_info()
    assert "CWL" in result.workflow_type_versions
    assert "cwltool" in result.workflow_engine_versions


def test_create_service_info_uses_defaults_for_missing_fields(mocker: "MockerFixture", tmp_path: Path) -> None:
    service_info_path = tmp_path.joinpath("service_info.json")
    service_info_path.write_text("{}", encoding="utf-8")

    from sapporo.config import AppConfig

    app_config = AppConfig(service_info=service_info_path)
    mock_get_config(mocker, app_config)

    result = create_service_info()
    assert result.id == "sapporo-service"
    assert result.name == "sapporo-service"
    assert result.type.model_dump() == {"group": "org.ga4gh", "artifact": "wes", "version": "1.1.0"}
    assert result.supported_wes_versions == ["1.1.0", "sapporo-wes-2.2.0"]
    assert result.default_workflow_engine_parameters == []
    assert result.default_workflow_engines == {}


def test_create_service_info_is_cached(mocker: "MockerFixture", tmp_path: Path) -> None:
    service_info_path = tmp_path.joinpath("service_info.json")
    service_info_path.write_text("{}", encoding="utf-8")

    from sapporo.config import AppConfig

    app_config = AppConfig(service_info=service_info_path)
    mock_get_config(mocker, app_config)

    result1 = create_service_info()
    result2 = create_service_info()
    assert result1 is result2


# === create_executable_wfs ===


def test_create_executable_wfs_reads_existing_file(mocker: "MockerFixture", tmp_path: Path) -> None:
    ewf_data = {"workflows": ["https://example.com/wf.cwl"]}
    ewf_path = tmp_path.joinpath("executable_workflows.json")
    ewf_path.write_text(json.dumps(ewf_data), encoding="utf-8")

    from sapporo.config import AppConfig

    app_config = AppConfig(executable_workflows=ewf_path)
    mock_get_config(mocker, app_config)

    result = create_executable_wfs()
    assert result.workflows == ["https://example.com/wf.cwl"]


def test_create_executable_wfs_returns_empty_when_file_missing(mocker: "MockerFixture", tmp_path: Path) -> None:
    ewf_path = tmp_path.joinpath("nonexistent.json")

    from sapporo.config import AppConfig

    app_config = AppConfig(executable_workflows=ewf_path)
    mock_get_config(mocker, app_config)

    result = create_executable_wfs()
    assert result.workflows == []


def test_create_executable_wfs_is_cached(mocker: "MockerFixture", tmp_path: Path) -> None:
    ewf_path = tmp_path.joinpath("nonexistent.json")

    from sapporo.config import AppConfig

    app_config = AppConfig(executable_workflows=ewf_path)
    mock_get_config(mocker, app_config)

    result1 = create_executable_wfs()
    result2 = create_executable_wfs()
    assert result1 is result2


# === create_run_log / create_run_status / create_run_summary ===

# Helper to create a minimal run directory structure


def _create_run_dir(tmp_path: Path, run_id: str, state: str = "COMPLETE") -> Path:
    run_dir = tmp_path.joinpath(run_id[:2]).joinpath(run_id)
    run_dir.mkdir(parents=True)

    run_dir.joinpath(RUN_DIR_STRUCTURE["state"]).write_text(state, encoding="utf-8")

    return run_dir


def test_create_run_status_returns_state(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.config import AppConfig
    from sapporo.factory import create_run_status

    app_config = AppConfig(run_dir=tmp_path)
    mock_get_config(mocker, app_config)

    run_id = "abcd1234-5678-9012-3456-789012345678"
    _create_run_dir(tmp_path, run_id, "RUNNING")

    status = create_run_status(run_id)
    assert status.run_id == run_id
    assert status.state == State.RUNNING


def test_create_run_status_returns_unknown_when_no_state_file(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.config import AppConfig
    from sapporo.factory import create_run_status

    app_config = AppConfig(run_dir=tmp_path)
    mock_get_config(mocker, app_config)

    run_id = "abcd1234-5678-9012-3456-789012345678"
    run_dir = tmp_path.joinpath(run_id[:2]).joinpath(run_id)
    run_dir.mkdir(parents=True)

    status = create_run_status(run_id)
    assert status.state == State.UNKNOWN


def test_create_run_summary_with_minimal_run_dir(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.config import AppConfig
    from sapporo.factory import create_run_summary

    app_config = AppConfig(run_dir=tmp_path)
    mock_get_config(mocker, app_config)

    run_id = "abcd1234-5678-9012-3456-789012345678"
    run_dir = _create_run_dir(tmp_path, run_id, "COMPLETE")
    run_dir.joinpath(RUN_DIR_STRUCTURE["start_time"]).write_text("2024-01-15T10:30:00Z", encoding="utf-8")
    run_dir.joinpath(RUN_DIR_STRUCTURE["end_time"]).write_text("2024-01-15T10:35:00Z", encoding="utf-8")

    summary = create_run_summary(run_id)
    assert summary.run_id == run_id
    assert summary.state == State.COMPLETE
    assert summary.start_time == "2024-01-15T10:30:00Z"
    assert summary.end_time == "2024-01-15T10:35:00Z"
    assert summary.tags == {}


def test_create_run_log_with_minimal_run_dir(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.config import AppConfig
    from sapporo.factory import create_run_log

    app_config = AppConfig(run_dir=tmp_path)
    mock_get_config(mocker, app_config)

    run_id = "abcd1234-5678-9012-3456-789012345678"
    run_dir = _create_run_dir(tmp_path, run_id, "COMPLETE")
    run_dir.joinpath(RUN_DIR_STRUCTURE["start_time"]).write_text("2024-01-15T10:30:00Z", encoding="utf-8")
    run_dir.joinpath(RUN_DIR_STRUCTURE["end_time"]).write_text("2024-01-15T10:35:00Z", encoding="utf-8")
    run_dir.joinpath(RUN_DIR_STRUCTURE["exit_code"]).write_text("0", encoding="utf-8")

    run_log = create_run_log(run_id)
    assert run_log.run_id == run_id
    assert run_log.state == State.COMPLETE
    assert run_log.run_log is not None
    assert run_log.run_log.start_time == "2024-01-15T10:30:00Z"
    assert run_log.run_log.end_time == "2024-01-15T10:35:00Z"
    assert run_log.run_log.exit_code == 0


# === create_service_info: default engines and default engine parameters ===


def test_create_service_info_flattens_default_engine_parameters_of_the_file(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    from sapporo.config import AppConfig

    service_info_path = tmp_path.joinpath("service_info.json")
    service_info_path.write_text(
        json.dumps(
            {
                "default_workflow_engine_parameters": {
                    "snakemake": [{"name": "--cores", "type": "int", "default_value": "1"}, {"name": "--use-conda"}],
                    "cwltool": [{"name": "--debug"}],
                    "nextflow": [],
                }
            }
        ),
        encoding="utf-8",
    )
    mock_get_config(mocker, AppConfig(service_info=service_info_path))

    params = create_service_info().default_workflow_engine_parameters

    assert [p.model_dump(exclude_none=True) for p in params] == [
        {"name": "--cores", "type": "int", "default_value": "1", "workflow_engine": "snakemake"},
        {"name": "--use-conda", "workflow_engine": "snakemake"},
        {"name": "--debug", "workflow_engine": "cwltool"},
    ]


def test_create_service_info_bundled_default_engines_name_supported_types_and_engines(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    from sapporo.app import _validate_default_wf_engines
    from sapporo.config import AppConfig

    mock_get_config(mocker, AppConfig(run_dir=tmp_path))

    service_info = create_service_info()

    assert set(service_info.default_workflow_engines) == set(service_info.workflow_type_versions)
    _validate_default_wf_engines(service_info)  # Should not raise


# === outputs of a run ===


def _run_with_outputs_json(mocker: "MockerFixture", tmp_path: Path, content: str | None) -> str:
    from sapporo.config import AppConfig

    from .conftest import create_run_dir

    mock_get_config(mocker, AppConfig(run_dir=tmp_path))
    run_id = "aabbccdd-0000-0000-0000-00000000c001"
    rd = create_run_dir(tmp_path, run_id)
    if content is not None:
        rd.joinpath(RUN_DIR_STRUCTURE["outputs"]).write_text(content, encoding="utf-8")
    return run_id


def test_create_run_log_without_outputs_json_has_no_outputs(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.factory import create_outputs_list_response, create_run_log

    run_id = _run_with_outputs_json(mocker, tmp_path, None)

    assert create_run_log(run_id).outputs is None
    assert create_outputs_list_response(run_id).outputs == {}


@pytest.mark.parametrize("content", ['{"file_name": "a.txt"}', '"a.txt"', "not json", "42", "null"])
def test_create_run_log_with_outputs_json_that_is_not_a_list_has_no_outputs(
    mocker: "MockerFixture", tmp_path: Path, content: str
) -> None:
    from sapporo.factory import create_outputs_list_response, create_run_log

    run_id = _run_with_outputs_json(mocker, tmp_path, content)

    assert create_run_log(run_id).outputs is None
    assert create_outputs_list_response(run_id).outputs == {}


def test_create_run_log_leaves_out_output_items_without_name_and_url(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.factory import create_run_log

    items = [
        {"file_name": "ok.txt", "file_url": "http://localhost/ok.txt"},
        {"file_name": "no-url.txt"},
        {"file_url": "http://localhost/no-name.txt"},
        {"file_name": 1, "file_url": "http://localhost/1"},
        "not an object",
        None,
    ]
    run_id = _run_with_outputs_json(mocker, tmp_path, json.dumps(items))

    outputs = create_run_log(run_id).outputs

    assert outputs is not None
    assert {name: output.model_dump(by_alias=True) for name, output in outputs.items()} == {
        "ok.txt": {"class": "File", "location": "http://localhost/ok.txt", "basename": "ok.txt"}
    }


@settings(max_examples=30)
@given(
    files=st.dictionaries(
        keys=st.text(min_size=1, max_size=30),
        values=st.text(max_size=60),
        max_size=6,
    )
)
def test_read_outputs_pbt_keeps_every_file_name_and_url(files: dict[str, str]) -> None:
    """Property: the outputs object has one entry for each item of outputs.json, with its URL as the location."""
    from pathlib import PurePosixPath
    from unittest.mock import patch

    from sapporo.factory import _read_outputs

    items = [{"file_name": name, "file_url": url} for name, url in files.items()]

    with patch("sapporo.run_io.read_file", return_value=items):
        outputs = _read_outputs("aabbccdd-0000-0000-0000-00000000c002")

    assert outputs is not None
    assert {name: output.location for name, output in outputs.items()} == files
    assert all(output.basename == PurePosixPath(name).name for name, output in outputs.items())
    assert all(output.class_ == "File" for output in outputs.values())


# === times of a run ===


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("2024-01-15T10:35:00", "2024-01-15T10:35:00Z"),
        ("2024-01-15T10:35:00Z", "2024-01-15T10:35:00Z"),
        ("garbage", "garbage"),
        ("", None),
    ],
)
def test_create_run_summary_returns_times_with_utc_offset(
    mocker: "MockerFixture", tmp_path: Path, written: str, expected: str | None
) -> None:
    from sapporo.config import AppConfig
    from sapporo.factory import create_log, create_run_summary

    from .conftest import create_run_dir

    mock_get_config(mocker, AppConfig(run_dir=tmp_path))
    run_id = "aabbccdd-0000-0000-0000-00000000c003"
    rd = create_run_dir(tmp_path, run_id, end_time=written)
    rd.joinpath(RUN_DIR_STRUCTURE["start_time"]).write_text(written, encoding="utf-8")

    summary = create_run_summary(run_id)
    log = create_log(run_id)

    assert (summary.start_time, summary.end_time) == (expected, expected)
    assert (log.start_time, log.end_time) == (expected, expected)


# === stdout and stderr of a run ===


def test_create_log_returns_urls_of_the_log_endpoints(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.config import AppConfig
    from sapporo.factory import create_log

    from .conftest import create_run_dir

    mock_get_config(mocker, AppConfig(run_dir=tmp_path, base_url="https://wes.example.org/api"))
    run_id = "aabbccdd-0000-0000-0000-00000000c010"
    create_run_dir(tmp_path, run_id, stdout_content="out", stderr_content="err")

    log = create_log(run_id)

    assert log.stdout == f"https://wes.example.org/api/runs/{run_id}/logs/stdout"
    assert log.stderr == f"https://wes.example.org/api/runs/{run_id}/logs/stderr"


@pytest.mark.parametrize(
    ("stdout_content", "stderr_content", "has_stdout", "has_stderr"),
    [(None, None, False, False), ("out", None, True, False), (None, "err", False, True), ("", "", True, True)],
)
def test_create_log_has_a_url_only_for_a_log_file_that_exists(
    mocker: "MockerFixture",
    tmp_path: Path,
    stdout_content: str | None,
    stderr_content: str | None,
    has_stdout: bool,
    has_stderr: bool,
) -> None:
    from sapporo.config import AppConfig
    from sapporo.factory import create_log

    from .conftest import create_run_dir

    mock_get_config(mocker, AppConfig(run_dir=tmp_path))
    run_id = "aabbccdd-0000-0000-0000-00000000c011"
    create_run_dir(tmp_path, run_id, stdout_content=stdout_content, stderr_content=stderr_content)

    log = create_log(run_id)

    assert (log.stdout is not None, log.stderr is not None) == (has_stdout, has_stderr)


def test_create_log_has_no_url_for_a_directory_in_place_of_a_log(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.config import AppConfig
    from sapporo.factory import create_log

    from .conftest import create_run_dir

    mock_get_config(mocker, AppConfig(run_dir=tmp_path))
    run_id = "aabbccdd-0000-0000-0000-00000000c012"
    rd = create_run_dir(tmp_path, run_id, stderr_content="err")
    rd.joinpath(RUN_DIR_STRUCTURE["stdout"]).mkdir()

    log = create_log(run_id)

    assert log.stdout is None
    assert log.stderr is not None


# === system logs of a run ===


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("[]", []),
        ('["a", "b"]', ["a", "b"]),
        ("", None),
        ('"one message"', ["one message"]),
        ("not json", ["not json"]),
        ('{"error": "x"}', ['{"error": "x"}']),
        ('["a", 1, {"k": null}]', ["a", "1", '{"k": null}']),
    ],
)
def test_create_log_reads_system_logs_of_any_shape_as_list_of_strings(
    mocker: "MockerFixture", tmp_path: Path, content: str, expected: list[str] | None
) -> None:
    from sapporo.config import AppConfig
    from sapporo.factory import create_log

    from .conftest import create_run_dir

    mock_get_config(mocker, AppConfig(run_dir=tmp_path))
    run_id = "aabbccdd-0000-0000-0000-00000000c004"
    create_run_dir(tmp_path, run_id, system_logs_content=content)

    assert create_log(run_id).system_logs == expected
