import json
import os
import signal
import subprocess
import time
import zipfile
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sapporo.config import RUN_DIR_STRUCTURE, AppConfig
from sapporo.schemas import RunRequest, State
from tests.unit.conftest import (
    create_run_dir,
    make_run_request_form,
    make_upload_file,
    mock_get_config,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from pytest_mock import MockerFixture


# === Helper ===


def _setup_config(mocker: "MockerFixture", tmp_path: Path) -> AppConfig:
    config = AppConfig(run_dir=tmp_path)
    mock_get_config(mocker, config)
    return config


# === resolve_run_dir ===


def test_resolve_run_dir_returns_path_with_two_char_prefix(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import resolve_run_dir

    run_id = "abcdef12-3456-7890-abcd-ef1234567890"
    result = resolve_run_dir(run_id)
    assert result.parent.name == "ab"
    assert result.name == run_id


def test_resolve_run_dir_returns_resolved_absolute_path(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import resolve_run_dir

    result = resolve_run_dir("abcdef12-3456-7890-abcd-ef1234567890")
    assert result.is_absolute()


# === resolve_content_path ===


@pytest.mark.parametrize(
    ("key", "expected_suffix"),
    [
        ("state", "state.txt"),
        ("run_request", "run_request.json"),
        ("exe_dir", "exe"),
        ("outputs_dir", "outputs"),
        ("stdout", "stdout.log"),
        ("stderr", "stderr.log"),
        ("pid", "run.pid"),
        ("cmd", "cmd.txt"),
        ("system_logs", "system_logs.json"),
    ],
)
def test_resolve_content_path_returns_correct_subpath_for_each_key(
    mocker: "MockerFixture", tmp_path: Path, key: str, expected_suffix: str
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import resolve_content_path

    run_id = "abcdef12-3456-7890-abcd-ef1234567890"
    result = resolve_content_path(run_id, key)  # type: ignore[arg-type]
    assert str(result).endswith(expected_suffix)


# === write_file / read_file roundtrip ===


def test_write_file_state_writes_enum_value_string(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import resolve_content_path, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000001"
    run_dir = tmp_path / run_id[:2] / run_id
    run_dir.mkdir(parents=True)

    write_file(run_id, "state", State.RUNNING)
    content = resolve_content_path(run_id, "state").read_text(encoding="utf-8")
    assert content == "RUNNING"


def test_write_file_json_key_writes_indented_json(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import resolve_content_path, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000002"
    run_dir = tmp_path / run_id[:2] / run_id
    run_dir.mkdir(parents=True)

    data = {"key": "value", "num": 42}
    write_file(run_id, "runtime_info", data)
    content = resolve_content_path(run_id, "runtime_info").read_text(encoding="utf-8")
    assert json.loads(content) == data
    assert "\n" in content  # indented


def test_write_file_wf_params_string_passes_through(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import resolve_content_path, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000003"
    run_dir = tmp_path / run_id[:2] / run_id
    run_dir.mkdir(parents=True)
    run_dir.joinpath("exe").mkdir(parents=True)

    raw_str = '{"input": "file.txt"}'
    write_file(run_id, "wf_params", raw_str)
    content = resolve_content_path(run_id, "wf_params").read_text(encoding="utf-8")
    assert content == raw_str


def test_write_file_plain_text_key_writes_str(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import resolve_content_path, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000004"
    run_dir = tmp_path / run_id[:2] / run_id
    run_dir.mkdir(parents=True)

    write_file(run_id, "start_time", "2024-01-01T00:00:00Z")
    content = resolve_content_path(run_id, "start_time").read_text(encoding="utf-8")
    assert content == "2024-01-01T00:00:00Z"


def test_write_file_creates_parent_directories(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import resolve_content_path, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000005"
    # Do NOT pre-create directories
    write_file(run_id, "state", State.UNKNOWN)
    assert resolve_content_path(run_id, "state").exists()


def test_read_file_dir_key_returns_none(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file

    run_id = "aabbccdd-0000-0000-0000-000000000006"
    create_run_dir(tmp_path, run_id)
    assert read_file(run_id, "exe_dir") is None
    assert read_file(run_id, "outputs_dir") is None


def test_read_file_nonexistent_returns_none(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file

    run_id = "aabbccdd-0000-0000-0000-000000000007"
    create_run_dir(tmp_path, run_id)
    assert read_file(run_id, "pid") is None


def test_read_file_run_request_returns_runrequest_model(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file

    run_id = "aabbccdd-0000-0000-0000-000000000008"
    create_run_dir(tmp_path, run_id)
    result = read_file(run_id, "run_request")
    assert isinstance(result, RunRequest)


def test_read_file_cmd_returns_shlex_split_list(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000009"
    create_run_dir(tmp_path, run_id)
    resolve_content_path(run_id, "cmd").write_text("docker run --rm image:latest", encoding="utf-8")
    result = read_file(run_id, "cmd")
    assert result == ["docker", "run", "--rm", "image:latest"]


def test_read_file_pid_returns_int(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000010"
    create_run_dir(tmp_path, run_id)
    resolve_content_path(run_id, "pid").write_text("12345", encoding="utf-8")
    assert read_file(run_id, "pid") == 12345


def test_read_file_exit_code_returns_int(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000011"
    create_run_dir(tmp_path, run_id)
    resolve_content_path(run_id, "exit_code").write_text("0", encoding="utf-8")
    assert read_file(run_id, "exit_code") == 0


def test_read_file_stdout_returns_raw_string(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000012"
    create_run_dir(tmp_path, run_id)
    resolve_content_path(run_id, "stdout").write_text("some output\nline2", encoding="utf-8")
    result = read_file(run_id, "stdout")
    assert result == "some output\nline2"


def test_read_file_system_logs_returns_json_list(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file

    run_id = "aabbccdd-0000-0000-0000-000000000013"
    create_run_dir(tmp_path, run_id)
    result = read_file(run_id, "system_logs")
    assert result == []


def test_read_file_fallback_json_parse(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000014"
    create_run_dir(tmp_path, run_id)
    resolve_content_path(run_id, "wf_engine_params").write_text('{"k": "v"}', encoding="utf-8")
    result = read_file(run_id, "wf_engine_params")
    assert result == {"k": "v"}


def test_read_file_fallback_raw_string(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000015"
    create_run_dir(tmp_path, run_id)
    resolve_content_path(run_id, "wf_engine_params").write_text("--some-flag", encoding="utf-8")
    result = read_file(run_id, "wf_engine_params")
    assert result == "--some-flag"


# === read_state ===


def test_read_state_existing_file_returns_state_enum(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state

    run_id = "aabbccdd-0000-0000-0000-000000000016"
    create_run_dir(tmp_path, run_id, state="RUNNING")
    result = read_state(run_id)
    assert result == State.RUNNING


def test_read_state_missing_file_returns_unknown(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state

    result = read_state("nonexistent-run-id-0000-000000000000")
    assert result == State.UNKNOWN


# === dump_runtime_info ===


def test_dump_runtime_info_contains_version_and_base_url(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import dump_runtime_info

    info = dump_runtime_info("test-run-id")
    assert "run_id" in info
    assert info["run_id"] == "test-run-id"
    assert "sapporo_version" in info
    assert "base_url" in info
    assert isinstance(info["sapporo_version"], str)
    assert isinstance(info["base_url"], str)


# === wf_engine_params_to_str ===


def test_wf_engine_params_to_str_with_explicit_params(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import wf_engine_params_to_str

    req = make_run_request_form(workflow_engine_parameters={"--outdir": "/tmp/out"})
    result = wf_engine_params_to_str(req)
    assert "--outdir" in result
    assert "/tmp/out" in result


def test_wf_engine_params_to_str_with_none_uses_defaults(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import wf_engine_params_to_str

    # The bundled service_info.json has defaults for snakemake only
    assert wf_engine_params_to_str(make_run_request_form(workflow_engine="snakemake")) == "--cores 1"
    assert wf_engine_params_to_str(make_run_request_form(workflow_engine="cwltool")) == ""


def test_wf_engine_params_to_str_with_none_uses_only_defaults_of_the_engine(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import wf_engine_params_to_str
    from sapporo.schemas import DefaultWorkflowEngineParameter

    mock_si = MagicMock()
    mock_si.default_workflow_engine_parameters = [
        DefaultWorkflowEngineParameter(name="--cores", default_value="2", workflow_engine="snakemake"),
        DefaultWorkflowEngineParameter(name="--debug", workflow_engine="cwltool"),
        DefaultWorkflowEngineParameter(name="--use-conda", workflow_engine="snakemake"),
    ]
    mocker.patch("sapporo.run.create_service_info", return_value=mock_si)

    assert wf_engine_params_to_str(make_run_request_form(workflow_engine="snakemake")) == "--cores 2 --use-conda"
    assert wf_engine_params_to_str(make_run_request_form(workflow_engine="cwltool")) == "--debug"
    assert wf_engine_params_to_str(make_run_request_form(workflow_engine="nextflow")) == ""


def test_wf_engine_params_to_str_empty_values_filtered(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import wf_engine_params_to_str

    req = make_run_request_form(workflow_engine_parameters={"--flag": "", "--outdir": "/tmp"})
    result = wf_engine_params_to_str(req)
    assert "--flag" in result
    assert "/tmp" in result
    # Empty value is filtered, so no double spaces
    assert "  " not in result


@settings(max_examples=20)
@given(
    keys=st.lists(st.text(min_size=1, max_size=10, alphabet="abcdefghij-_"), min_size=0, max_size=5),
    values=st.lists(st.text(min_size=0, max_size=10, alphabet="abcdefghij/._"), min_size=0, max_size=5),
)
def test_wf_engine_params_to_str_arbitrary_params_no_empty_tokens(keys: list[str], values: list[str]) -> None:
    from sapporo.run import wf_engine_params_to_str

    params = dict(zip(keys, values, strict=False))
    req = make_run_request_form(workflow_engine_parameters=params or None)

    if params:
        result = wf_engine_params_to_str(req)
        # No empty tokens: no leading/trailing/double spaces
        tokens = result.split(" ")
        for token in tokens:
            assert token != "" or result == ""


# === write_wf_attachment ===


def test_write_wf_attachment_writes_uploaded_files(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import resolve_content_path, write_wf_attachment

    run_id = "aabbccdd-0000-0000-0000-000000000020"
    create_run_dir(tmp_path, run_id)

    upload = make_upload_file("input.txt", b"hello world")
    req = make_run_request_form(workflow_attachment=[upload])
    write_wf_attachment(run_id, req)

    written = resolve_content_path(run_id, "exe_dir") / "input.txt"
    assert written.exists()
    assert written.read_bytes() == b"hello world"


def test_write_wf_attachment_preserves_subdirectory(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import resolve_content_path, write_wf_attachment

    run_id = "aabbccdd-0000-0000-0000-000000000021"
    create_run_dir(tmp_path, run_id)

    upload = make_upload_file("subdir/input.txt", b"nested")
    req = make_run_request_form(workflow_attachment=[upload])
    write_wf_attachment(run_id, req)

    written = resolve_content_path(run_id, "exe_dir") / "subdir" / "input.txt"
    assert written.exists()
    assert written.read_bytes() == b"nested"


def test_write_wf_attachment_skips_empty_filename(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import resolve_content_path, write_wf_attachment

    run_id = "aabbccdd-0000-0000-0000-000000000022"
    create_run_dir(tmp_path, run_id)

    upload = make_upload_file("", b"should be skipped")
    upload.filename = ""
    req = make_run_request_form(workflow_attachment=[upload])
    write_wf_attachment(run_id, req)

    exe_dir = resolve_content_path(run_id, "exe_dir")
    # Only the pre-existing workflow_params.json should exist
    files = list(exe_dir.iterdir())
    assert all(f.name == "workflow_params.json" for f in files if f.is_file())


# === download_wf_attachment (httpx mock) ===


@pytest.mark.asyncio
async def test_download_wf_attachment_fails_on_non_http_scheme(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import download_wf_attachment, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000024"
    create_run_dir(tmp_path, run_id)

    req = make_run_request_form(
        workflow_attachment_obj=[{"file_name": "local.txt", "file_url": "ftp://example.com/local.txt"}]
    )
    with pytest.raises(Exception, match="URL scheme must be http or https"):
        await download_wf_attachment(run_id, req)

    written = resolve_content_path(run_id, "exe_dir") / "local.txt"
    assert not written.exists()


# === fork_run (Popen mock) ===


def test_fork_run_calls_popen_with_run_sh(mocker: "MockerFixture", tmp_path: Path) -> None:
    config = _setup_config(mocker, tmp_path)
    from sapporo.run import fork_run

    run_id = "aabbccdd-0000-0000-0000-000000000030"
    create_run_dir(tmp_path, run_id)

    mock_process = MagicMock()
    mock_process.pid = 9999
    mock_popen = mocker.patch("sapporo.run.Popen", return_value=mock_process)

    fork_run(run_id)

    mock_popen.assert_called_once()
    call_args = mock_popen.call_args
    assert str(config.run_sh) in call_args[0][0][1]


def test_fork_run_sets_state_to_queued(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import fork_run, read_state

    run_id = "aabbccdd-0000-0000-0000-000000000031"
    create_run_dir(tmp_path, run_id)

    mock_process = MagicMock()
    mock_process.pid = 9999
    mocker.patch("sapporo.run.Popen", return_value=mock_process)

    fork_run(run_id)
    assert read_state(run_id) == State.QUEUED


def test_fork_run_leaves_run_pid_to_run_sh(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import fork_run, read_file

    run_id = "aabbccdd-0000-0000-0000-000000000032"
    create_run_dir(tmp_path, run_id)

    mock_process = MagicMock()
    mock_process.pid = 12345
    mocker.patch("sapporo.run.Popen", return_value=mock_process)

    assert fork_run(run_id) is mock_process
    assert read_file(run_id, "pid") is None


# === post_run_task ===


@pytest.mark.asyncio
async def test_post_run_task_success_calls_download_and_fork(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import post_run_task

    run_id = "aabbccdd-0000-0000-0000-000000000034"
    create_run_dir(tmp_path, run_id)

    mock_download = mocker.patch("sapporo.run.download_wf_attachment", new_callable=AsyncMock)
    mock_fork = mocker.patch("sapporo.run.fork_run")

    req = make_run_request_form()
    await post_run_task(run_id, req)

    mock_download.assert_called_once_with(run_id, req)
    mock_fork.assert_called_once_with(run_id)


@pytest.mark.asyncio
async def test_post_run_task_exception_sets_system_error(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import post_run_task, read_file, read_state

    run_id = "aabbccdd-0000-0000-0000-000000000035"
    create_run_dir(tmp_path, run_id)

    mocker.patch(
        "sapporo.run.download_wf_attachment", new_callable=AsyncMock, side_effect=RuntimeError("download failed")
    )

    req = make_run_request_form()
    await post_run_task(run_id, req)

    assert read_state(run_id) == State.SYSTEM_ERROR
    system_logs = read_file(run_id, "system_logs")
    assert len(system_logs) > 0
    assert "download failed" in system_logs[0]


# === append_system_logs ===


def test_append_system_logs_appends_to_empty_list(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import append_system_logs, read_file

    run_id = "aabbccdd-0000-0000-0000-000000000036"
    create_run_dir(tmp_path, run_id)

    append_system_logs(run_id, "first log entry")
    result = read_file(run_id, "system_logs")
    assert result == ["first log entry"]


def test_append_system_logs_appends_to_existing_list(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import append_system_logs, read_file

    run_id = "aabbccdd-0000-0000-0000-000000000037"
    create_run_dir(tmp_path, run_id)

    append_system_logs(run_id, "first")
    append_system_logs(run_id, "second")
    result = read_file(run_id, "system_logs")
    assert result == ["first", "second"]


# === prepare_run_dir ===


def test_prepare_run_dir_creates_directory_structure(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import prepare_run_dir, resolve_content_path, resolve_run_dir

    run_id = "aabbccdd-0000-0000-0000-000000000040"
    req = make_run_request_form()
    prepare_run_dir(run_id, req, None)

    assert resolve_run_dir(run_id).exists()
    assert resolve_content_path(run_id, "exe_dir").exists()
    assert resolve_content_path(run_id, "outputs_dir").exists()


def test_prepare_run_dir_writes_initial_files(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import prepare_run_dir, read_file, read_state

    run_id = "aabbccdd-0000-0000-0000-000000000041"
    req = make_run_request_form()
    prepare_run_dir(run_id, req, None)

    assert read_state(run_id) == State.INITIALIZING
    assert read_file(run_id, "start_time") is not None
    assert read_file(run_id, "runtime_info") is not None
    assert read_file(run_id, "run_request") is not None
    assert read_file(run_id, "system_logs") == []


def test_prepare_run_dir_with_username_writes_username_file(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import prepare_run_dir, read_file

    run_id = "aabbccdd-0000-0000-0000-000000000042"
    req = make_run_request_form()
    prepare_run_dir(run_id, req, "alice")

    assert read_file(run_id, "username") == "alice"


def test_prepare_run_dir_without_username_skips_username_file(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import prepare_run_dir, read_file

    run_id = "aabbccdd-0000-0000-0000-000000000043"
    req = make_run_request_form()
    prepare_run_dir(run_id, req, None)

    assert read_file(run_id, "username") is None


# === dump_outputs_list ===


def test_dump_outputs_list_writes_outputs_json(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import dump_outputs_list, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000050"
    rd = create_run_dir(tmp_path, run_id)

    outputs_dir = resolve_content_path(run_id, "outputs_dir")
    (outputs_dir / "result.txt").write_text("result data", encoding="utf-8")

    dump_outputs_list(rd)

    outputs_json = rd / RUN_DIR_STRUCTURE["outputs"]
    assert outputs_json.exists()
    data = json.loads(outputs_json.read_text(encoding="utf-8"))
    assert len(data) == 1
    assert data[0]["file_name"] == "result.txt"
    assert "result.txt" in data[0]["file_url"]


def test_dump_outputs_list_empty_outputs_dir(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import dump_outputs_list

    run_id = "aabbccdd-0000-0000-0000-000000000051"
    rd = create_run_dir(tmp_path, run_id)

    dump_outputs_list(rd)

    outputs_json = rd / RUN_DIR_STRUCTURE["outputs"]
    data = json.loads(outputs_json.read_text(encoding="utf-8"))
    assert data == []


def test_dump_outputs_list_nested_files(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import dump_outputs_list, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000052"
    rd = create_run_dir(tmp_path, run_id)

    outputs_dir = resolve_content_path(run_id, "outputs_dir")
    subdir = outputs_dir / "subdir"
    subdir.mkdir()
    (subdir / "nested.txt").write_text("nested", encoding="utf-8")

    dump_outputs_list(rd)

    outputs_json = rd / RUN_DIR_STRUCTURE["outputs"]
    data = json.loads(outputs_json.read_text(encoding="utf-8"))
    assert len(data) == 1
    assert "subdir/nested.txt" in data[0]["file_name"]


# === list_files ===


def test_list_files_returns_all_files_recursively(tmp_path: Path) -> None:
    from sapporo.run import list_files

    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    subdir = tmp_path / "sub"
    subdir.mkdir()
    (subdir / "b.txt").write_text("b", encoding="utf-8")

    result = list(list_files(tmp_path, tmp_path))
    names = {f.name for f in result}
    assert names == {"a.txt", "b.txt"}


def test_list_files_empty_dir_returns_empty(tmp_path: Path) -> None:
    from sapporo.run import list_files

    result = list(list_files(tmp_path, tmp_path))
    assert result == []


# === glob_all_run_ids ===


def test_glob_all_run_ids_finds_all_runs(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import glob_all_run_ids

    create_run_dir(tmp_path, "aabbccdd-0000-0000-0000-000000000060")
    create_run_dir(tmp_path, "bbccddee-0000-0000-0000-000000000061")

    run_ids = glob_all_run_ids()
    assert set(run_ids) == {"aabbccdd-0000-0000-0000-000000000060", "bbccddee-0000-0000-0000-000000000061"}


def test_glob_all_run_ids_empty_run_dir(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import glob_all_run_ids

    assert glob_all_run_ids() == []


# === cancel_run_task (os.kill mock) ===


def test_cancel_run_task_initializing_sets_canceling(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import cancel_run_task, read_state

    run_id = "aabbccdd-0000-0000-0000-000000000070"
    create_run_dir(tmp_path, run_id, state="INITIALIZING")

    cancel_run_task(run_id)
    assert read_state(run_id) == State.CANCELING


def test_cancel_run_task_queued_sends_sigusr1(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import cancel_run_task, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000071"
    create_run_dir(tmp_path, run_id, state="QUEUED")
    resolve_content_path(run_id, "pid").write_text("99999", encoding="utf-8")

    mocker.patch("sapporo.run._run_sh_alive", return_value=True)
    mock_kill = mocker.patch("sapporo.run.os.kill")
    cancel_run_task(run_id)

    mock_kill.assert_called_once_with(99999, signal.SIGUSR1)


def test_cancel_run_task_running_sends_sigusr1(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import cancel_run_task, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000072"
    create_run_dir(tmp_path, run_id, state="RUNNING")
    resolve_content_path(run_id, "pid").write_text("88888", encoding="utf-8")

    mocker.patch("sapporo.run._run_sh_alive", return_value=True)
    mock_kill = mocker.patch("sapporo.run.os.kill")
    cancel_run_task(run_id)

    mock_kill.assert_called_once_with(88888, signal.SIGUSR1)


def test_cancel_run_task_no_pid_leaves_canceling_for_run_sh_to_pick_up(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import cancel_run_task, read_state

    run_id = "aabbccdd-0000-0000-0000-000000000073"
    create_run_dir(tmp_path, run_id, state="QUEUED")
    # run.sh has not written run.pid yet
    mock_kill = mocker.patch("sapporo.run.os.kill")

    cancel_run_task(run_id)

    mock_kill.assert_not_called()
    assert read_state(run_id) == State.CANCELING


def test_cancel_run_task_complete_does_nothing(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import cancel_run_task, read_state

    run_id = "aabbccdd-0000-0000-0000-000000000074"
    create_run_dir(tmp_path, run_id, state="COMPLETE")

    cancel_run_task(run_id)
    assert read_state(run_id) == State.COMPLETE


# === delete_run_task ===


def test_delete_run_task_removes_files_except_keepfiles(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import KEEP_FILES, delete_run_task, resolve_run_dir

    run_id = "aabbccdd-0000-0000-0000-000000000080"
    create_run_dir(tmp_path, run_id, state="COMPLETE", end_time="2024-01-01T01:00:00Z", username="alice")

    delete_run_task(run_id)

    run_dir = resolve_run_dir(run_id)
    remaining = {p.name for p in run_dir.iterdir()}
    assert remaining == set(KEEP_FILES)


def test_delete_run_task_sets_state_to_deleted(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import delete_run_task, read_state

    run_id = "aabbccdd-0000-0000-0000-000000000081"
    create_run_dir(tmp_path, run_id, state="COMPLETE")

    delete_run_task(run_id)

    assert read_state(run_id) == State.DELETED


# === outputs_zip_stream ===


def test_outputs_zip_stream_produces_valid_zip(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import outputs_zip_stream, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000090"
    create_run_dir(tmp_path, run_id)

    outputs_dir = resolve_content_path(run_id, "outputs_dir")
    (outputs_dir / "result.txt").write_text("hello", encoding="utf-8")

    stream, content_length = outputs_zip_stream(run_id)
    data = b"".join(stream)
    assert content_length == len(data)
    with zipfile.ZipFile(BytesIO(data)) as zf:
        names = zf.namelist()
        assert any("result.txt" in name for name in names)


def test_outputs_zip_stream_uses_custom_name(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import outputs_zip_stream, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000091"
    create_run_dir(tmp_path, run_id)

    outputs_dir = resolve_content_path(run_id, "outputs_dir")
    (outputs_dir / "out.txt").write_text("data", encoding="utf-8")

    stream, content_length = outputs_zip_stream(run_id, "my_project")
    data = b"".join(stream)
    assert content_length == len(data)
    with zipfile.ZipFile(BytesIO(data)) as zf:
        names = zf.namelist()
        assert any(name.startswith("my_project/") for name in names)


def test_outputs_zip_stream_includes_empty_dirs(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import outputs_zip_stream, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000092"
    create_run_dir(tmp_path, run_id)

    outputs_dir = resolve_content_path(run_id, "outputs_dir")
    (outputs_dir / "empty_dir").mkdir()

    stream, content_length = outputs_zip_stream(run_id)
    data = b"".join(stream)
    assert content_length == len(data)
    with zipfile.ZipFile(BytesIO(data)) as zf:
        names = zf.namelist()
        assert any("empty_dir/" in name for name in names)


def test_outputs_zip_stream_empty_outputs(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import outputs_zip_stream

    run_id = "aabbccdd-0000-0000-0000-000000000093"
    create_run_dir(tmp_path, run_id)

    stream, content_length = outputs_zip_stream(run_id)
    data = b"".join(stream)
    assert content_length == len(data)
    with zipfile.ZipFile(BytesIO(data)) as zf:
        # zipstream-ng includes a root directory entry even for empty dirs
        file_names = [n for n in zf.namelist() if not n.endswith("/")]
        assert file_names == []


# === bulk_delete_run_tasks ===


def test_bulk_delete_run_tasks_deletes_multiple_runs(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import bulk_delete_run_tasks, read_state

    ids = ["aabbccdd-0000-0000-0000-0000000000a0", "aabbccdd-0000-0000-0000-0000000000a1"]
    for rid in ids:
        create_run_dir(tmp_path, rid, state="COMPLETE")

    bulk_delete_run_tasks(ids)

    for rid in ids:
        assert read_state(rid) == State.DELETED


def test_bulk_delete_run_tasks_one_failure_raises(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import bulk_delete_run_tasks

    ids = ["aabbccdd-0000-0000-0000-0000000000b0", "aabbccdd-0000-0000-0000-0000000000b1"]
    for rid in ids:
        create_run_dir(tmp_path, rid, state="COMPLETE")

    def failing_delete(run_id: str) -> None:
        if run_id == ids[1]:
            msg = "Simulated failure"
            raise RuntimeError(msg)
        from sapporo.run import cancel_run_task, write_file

        cancel_run_task(run_id)
        write_file(run_id, "state", State.DELETED)

    mocker.patch("sapporo.run.delete_run_task", side_effect=failing_delete)

    with pytest.raises(Exception, match="Failed to delete run"):
        bulk_delete_run_tasks(ids)


# === remove_old_runs ===


def test_remove_old_runs_with_none_days_does_nothing(mocker: "MockerFixture", tmp_path: Path) -> None:
    config = AppConfig(run_dir=tmp_path, run_remove_older_than_days=None)
    mock_get_config(mocker, config)
    from sapporo.run import remove_old_runs

    mock_list_old = mocker.patch("sapporo.database.list_old_runs_db")
    remove_old_runs()
    mock_list_old.assert_not_called()


def test_remove_old_runs_deletes_old_entries(mocker: "MockerFixture", tmp_path: Path) -> None:
    config = AppConfig(run_dir=tmp_path, run_remove_older_than_days=7)
    mock_get_config(mocker, config)
    from sapporo.run import remove_old_runs

    mock_run = MagicMock()
    mock_run.run_id = "aabbccdd-0000-0000-0000-0000000000c0"
    create_run_dir(tmp_path, mock_run.run_id, state="COMPLETE")

    mocker.patch("sapporo.database.list_old_runs_db", return_value=[mock_run])

    remove_old_runs()

    from sapporo.run import read_state

    assert read_state(mock_run.run_id) == State.DELETED


# === recover_orphaned_runs ===

NON_TERMINAL_STATES = [
    State.INITIALIZING,
    State.QUEUED,
    State.RUNNING,
    State.PAUSED,
    State.PREEMPTED,
    State.CANCELING,
    State.DELETING,
]

TERMINAL_STATES = [
    State.COMPLETE,
    State.EXECUTOR_ERROR,
    State.SYSTEM_ERROR,
    State.CANCELED,
    State.DELETED,
]


def test_reconcile_runs_marks_running_no_pid_as_system_error(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000d00"
    create_run_dir(tmp_path, run_id, state="RUNNING")

    reconcile_runs()
    assert read_state(run_id) == State.SYSTEM_ERROR


def test_reconcile_runs_marks_queued_no_pid_as_system_error(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000d01"
    create_run_dir(tmp_path, run_id, state="QUEUED")

    reconcile_runs()
    assert read_state(run_id) == State.SYSTEM_ERROR


def test_reconcile_runs_marks_initializing_no_pid_as_system_error(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000d02"
    create_run_dir(tmp_path, run_id, state="INITIALIZING")

    reconcile_runs()
    assert read_state(run_id) == State.SYSTEM_ERROR


def test_reconcile_runs_marks_canceling_no_pid_as_system_error(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000d03"
    create_run_dir(tmp_path, run_id, state="CANCELING")

    reconcile_runs()
    assert read_state(run_id) == State.SYSTEM_ERROR


def test_reconcile_runs_marks_deleting_no_pid_as_system_error(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000d04"
    create_run_dir(tmp_path, run_id, state="DELETING")

    reconcile_runs()
    assert read_state(run_id) == State.SYSTEM_ERROR


@pytest.mark.parametrize("state", TERMINAL_STATES, ids=lambda s: s.value)
def test_reconcile_runs_skips_terminal_states(mocker: "MockerFixture", tmp_path: Path, state: State) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000d10"
    create_run_dir(tmp_path, run_id, state=state.value)

    reconcile_runs()
    assert read_state(run_id) == state


def test_reconcile_runs_skips_unknown(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000d11"
    create_run_dir(tmp_path, run_id, state="UNKNOWN")

    reconcile_runs()
    assert read_state(run_id) == State.UNKNOWN


def test_reconcile_runs_writes_end_time(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000d20"
    create_run_dir(tmp_path, run_id, state="RUNNING")

    reconcile_runs()
    end_time = read_file(run_id, "end_time")
    assert end_time is not None
    assert len(end_time) > 0


def test_reconcile_runs_appends_system_logs_with_reason(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000d21"
    create_run_dir(tmp_path, run_id, state="RUNNING")

    reconcile_runs()
    system_logs = read_file(run_id, "system_logs")
    assert len(system_logs) == 1
    assert "Reconciled run" in system_logs[0]
    assert "RUNNING" in system_logs[0]
    assert "no pid file" in system_logs[0]


def test_reconcile_runs_no_orphans_does_nothing(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000d30"
    create_run_dir(tmp_path, run_id, state="COMPLETE")

    reconcile_runs()
    assert read_state(run_id) == State.COMPLETE


def test_reconcile_runs_mixed_states(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state, reconcile_runs

    complete_id = "aabbccdd-0000-0000-0000-000000000d40"
    running_id = "aabbccdd-0000-0000-0000-000000000d41"
    queued_id = "bbccddee-0000-0000-0000-000000000d42"
    create_run_dir(tmp_path, complete_id, state="COMPLETE")
    create_run_dir(tmp_path, running_id, state="RUNNING")
    create_run_dir(tmp_path, queued_id, state="QUEUED")

    reconcile_runs()

    assert read_state(complete_id) == State.COMPLETE
    assert read_state(running_id) == State.SYSTEM_ERROR
    assert read_state(queued_id) == State.SYSTEM_ERROR


def test_reconcile_runs_pid_alive_skips(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state, reconcile_runs, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000d50"
    create_run_dir(tmp_path, run_id, state="RUNNING")
    write_file(run_id, "pid", 99999)

    mocker.patch("sapporo.run._run_sh_alive", return_value=True)
    reconcile_runs()
    assert read_state(run_id) == State.RUNNING


def test_reconcile_runs_pid_dead_marks_system_error(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file, read_state, reconcile_runs, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000d51"
    create_run_dir(tmp_path, run_id, state="RUNNING")
    write_file(run_id, "pid", 99999)

    mocker.patch("sapporo.run._run_sh_alive", return_value=False)
    reconcile_runs()
    assert read_state(run_id) == State.SYSTEM_ERROR
    system_logs = read_file(run_id, "system_logs")
    assert "process vanished" in system_logs[0]


def test_reconcile_runs_no_pid_marks_system_error_with_reason(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file, read_state, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000d52"
    create_run_dir(tmp_path, run_id, state="INITIALIZING")

    reconcile_runs()
    assert read_state(run_id) == State.SYSTEM_ERROR
    system_logs = read_file(run_id, "system_logs")
    assert "no pid file" in system_logs[0]


@settings(max_examples=30)
@given(
    states=st.lists(
        st.sampled_from(list(State)),
        min_size=1,
        max_size=8,
    ),
)
def test_reconcile_runs_pbt_only_non_terminal_reconciled(states: list[State]) -> None:
    """Property: after reconciliation, every run is in a terminal state or UNKNOWN."""
    import tempfile

    from sapporo.config import AppConfig

    terminal_states = {
        State.COMPLETE,
        State.EXECUTOR_ERROR,
        State.SYSTEM_ERROR,
        State.CANCELED,
        State.DELETED,
        State.UNKNOWN,
    }

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        config = AppConfig(run_dir=tmp_path)

        # Directly patch get_config at import time. reconcile_runs also writes the run index.
        import sapporo.database
        import sapporo.run_io

        original_get_config = sapporo.run_io.get_config  # type: ignore[attr-defined]
        original_db_get_config = sapporo.database.get_config  # type: ignore[attr-defined]
        sapporo.run_io.get_config = lambda: config  # type: ignore[attr-defined, assignment]
        sapporo.database.get_config = lambda: config  # type: ignore[attr-defined, assignment]
        sapporo.database.create_db_engine.cache_clear()

        try:
            run_ids = []
            for i, state in enumerate(states):
                run_id = f"aabbccdd-0000-0000-0000-{i:012d}"
                create_run_dir(tmp_path, run_id, state=state.value)
                run_ids.append(run_id)

            from sapporo.run import reconcile_runs

            reconcile_runs()

            from sapporo.run import read_state

            for run_id in run_ids:
                assert read_state(run_id) in terminal_states
        finally:
            sapporo.run_io.get_config = original_get_config  # type: ignore[attr-defined]
            sapporo.database.get_config = original_db_get_config  # type: ignore[attr-defined]
            sapporo.database.create_db_engine.cache_clear()


# === download_wf_attachment retry ===


# === post_run_task exit code ===


@pytest.mark.asyncio
async def test_post_run_task_failure_writes_exit_code(mocker: "MockerFixture", tmp_path: Path) -> None:
    """A failure before fork_run must still report an exit code, not exitCode=null."""
    _setup_config(mocker, tmp_path)
    from sapporo.run import POST_RUN_TASK_FAILURE_EXIT_CODE, post_run_task, read_file, read_state

    run_id = "aabbccdd-0000-0000-0000-000000000094"
    create_run_dir(tmp_path, run_id, state="INITIALIZING")

    mocker.patch("sapporo.run.download_wf_attachment", side_effect=Exception("attachment download failed"))

    await post_run_task(run_id, make_run_request_form())

    assert read_state(run_id) == State.SYSTEM_ERROR
    assert read_file(run_id, "exit_code") == POST_RUN_TASK_FAILURE_EXIT_CODE


# === reconcile_runs / append_system_logs / remove_old_runs: run directories that cannot be processed ===


def test_reconcile_runs_skips_run_with_invalid_state_and_reconciles_others(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_state, reconcile_runs

    broken = "aabbccdd-0000-0000-0000-0000000000d0"
    stuck = "aabbccdd-0000-0000-0000-0000000000d1"
    create_run_dir(tmp_path, broken, state="NOT_A_STATE")
    create_run_dir(tmp_path, stuck, state="RUNNING")

    reconcile_runs()

    assert read_state(stuck) == State.SYSTEM_ERROR
    assert tmp_path.joinpath(broken[:2], broken, "state.txt").read_text(encoding="utf-8") == "NOT_A_STATE"


def test_reconcile_runs_tolerates_system_logs_that_is_not_a_list(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file, read_state, reconcile_runs

    rid = "aabbccdd-0000-0000-0000-0000000000d2"
    create_run_dir(tmp_path, rid, state="RUNNING", system_logs_content='{"note": "not a list"}')

    reconcile_runs()

    assert read_state(rid) == State.SYSTEM_ERROR
    logs = read_file(rid, "system_logs")
    assert isinstance(logs, list)
    assert len(logs) == 2
    assert "Reconciled run" in logs[1]


def test_reconcile_runs_continues_after_one_run_fails(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    import sapporo.run as run_module
    from sapporo.run import read_state, reconcile_runs

    failing = "aabbccdd-0000-0000-0000-0000000000d3"
    other = "aabbccdd-0000-0000-0000-0000000000d4"
    create_run_dir(tmp_path, failing, state="RUNNING")
    create_run_dir(tmp_path, other, state="RUNNING")

    original_append = run_module.append_system_logs

    def flaky_append(run_id: str, log: str) -> None:
        if run_id == failing:
            msg = "Simulated disk failure"
            raise OSError(msg)
        original_append(run_id, log)

    mocker.patch("sapporo.run.append_system_logs", side_effect=flaky_append)

    reconcile_runs()

    assert read_state(other) == State.SYSTEM_ERROR


def test_append_system_logs_wraps_non_list_content(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import append_system_logs, read_file

    rid = "aabbccdd-0000-0000-0000-0000000000d5"
    create_run_dir(tmp_path, rid, system_logs_content='"plain text"')

    append_system_logs(rid, "new entry")

    assert read_file(rid, "system_logs") == ["plain text", "new entry"]


def test_remove_old_runs_continues_when_one_delete_fails(mocker: "MockerFixture", tmp_path: Path) -> None:
    config = AppConfig(run_dir=tmp_path, run_remove_older_than_days=7)
    mock_get_config(mocker, config)
    from sapporo.run import read_state, remove_old_runs, write_file

    ids = ["aabbccdd-0000-0000-0000-0000000000d6", "aabbccdd-0000-0000-0000-0000000000d7"]
    old_runs = []
    for rid in ids:
        create_run_dir(tmp_path, rid, state="COMPLETE")
        run = MagicMock()
        run.run_id = rid
        old_runs.append(run)
    mocker.patch("sapporo.database.list_old_runs_db", return_value=old_runs)

    def failing_delete(run_id: str) -> None:
        if run_id == ids[0]:
            msg = "Simulated failure"
            raise RuntimeError(msg)
        write_file(run_id, "state", State.DELETED)

    mocker.patch("sapporo.run.delete_run_task", side_effect=failing_delete)

    remove_old_runs()

    assert read_state(ids[1]) == State.DELETED
    assert read_state(ids[0]) == State.COMPLETE


# === _run_sh_alive / run.pid handling ===


@pytest.fixture
def unrelated_process() -> "Iterator[subprocess.Popen[bytes]]":
    process = subprocess.Popen(["/bin/sleep", "60"])
    yield process
    process.kill()
    process.wait()


def test_run_sh_alive_true_for_process_started_with_run_dir(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import _run_sh_alive, resolve_run_dir

    run_id = "aabbccdd-0000-0000-0000-000000000e00"
    # Started like fork_run does: bash <script> <run_dir>, so the run directory is in argv
    script = tmp_path / "fake_run.sh"
    script.write_text("sleep 60\n", encoding="utf-8")
    process = subprocess.Popen(["/bin/bash", str(script), str(resolve_run_dir(run_id))])
    try:
        assert _run_sh_alive(run_id, process.pid) is True
    finally:
        process.kill()
        process.wait()

    assert _run_sh_alive(run_id, process.pid) is False


def test_run_sh_alive_false_for_unrelated_process(
    mocker: "MockerFixture", tmp_path: Path, unrelated_process: "subprocess.Popen[bytes]"
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import _run_sh_alive

    run_id = "aabbccdd-0000-0000-0000-000000000e01"

    assert _run_sh_alive(run_id, unrelated_process.pid) is False
    assert _run_sh_alive(run_id, os.getpid()) is False


@pytest.mark.parametrize("content", ["0", "-1", "1", "abc", ""])
def test_read_file_pid_rejects_values_that_cannot_be_run_sh(
    mocker: "MockerFixture", tmp_path: Path, content: str
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import read_file, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000e02"
    create_run_dir(tmp_path, run_id, state="RUNNING")
    resolve_content_path(run_id, "pid").write_text(content, encoding="utf-8")

    assert read_file(run_id, "pid") is None


def test_cancel_run_task_running_with_dead_pid_leaves_canceling_without_signal(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import cancel_run_task, read_state, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000e03"
    create_run_dir(tmp_path, run_id, state="RUNNING")
    resolve_content_path(run_id, "pid").write_text("99999", encoding="utf-8")

    mocker.patch("sapporo.run._run_sh_alive", return_value=False)
    mock_kill = mocker.patch("sapporo.run.os.kill")
    cancel_run_task(run_id)

    mock_kill.assert_not_called()
    assert read_state(run_id) == State.CANCELING


def test_delete_run_task_does_not_wait_for_or_kill_reused_pid(
    mocker: "MockerFixture", tmp_path: Path, unrelated_process: "subprocess.Popen[bytes]"
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import delete_run_task, read_state, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000e04"
    create_run_dir(tmp_path, run_id, state="COMPLETE")
    resolve_content_path(run_id, "pid").write_text(str(unrelated_process.pid), encoding="utf-8")

    started = time.monotonic()
    delete_run_task(run_id)

    assert time.monotonic() - started < 5
    assert unrelated_process.poll() is None
    assert read_state(run_id) == State.DELETED


def test_fork_run_passes_cancel_grace_seconds_to_run_sh(mocker: "MockerFixture", tmp_path: Path) -> None:
    config = AppConfig(run_dir=tmp_path, cancel_grace_seconds=5)
    mock_get_config(mocker, config)
    from sapporo.run import fork_run

    run_id = "aabbccdd-0000-0000-0000-000000000e05"
    create_run_dir(tmp_path, run_id, state="INITIALIZING")
    mock_popen = mocker.patch("sapporo.run.Popen")
    mock_popen.return_value.pid = 4242

    fork_run(run_id)

    assert mock_popen.call_args.kwargs["env"]["SAPPORO_CANCEL_GRACE_SECONDS"] == "5"


# === cancel / delete while attachments are downloading (INITIALIZING) ===


def test_fork_run_canceling_does_not_start_run_sh(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import RunPreparationAbortedError, fork_run

    run_id = "aabbccdd-0000-0000-0000-000000000f00"
    create_run_dir(tmp_path, run_id, state="CANCELING")
    mock_popen = mocker.patch("sapporo.run.Popen")

    with pytest.raises(RunPreparationAbortedError):
        fork_run(run_id)

    mock_popen.assert_not_called()


@pytest.mark.asyncio
async def test_post_run_task_canceled_during_download_writes_canceled(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import post_run_task, read_file, read_state, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000f01"
    create_run_dir(tmp_path, run_id, state="INITIALIZING")

    async def cancel_while_downloading(run_id: str, _req: object) -> None:
        write_file(run_id, "state", State.CANCELING)

    mocker.patch("sapporo.run.download_wf_attachment", side_effect=cancel_while_downloading)
    mock_popen = mocker.patch("sapporo.run.Popen")

    await post_run_task(run_id, make_run_request_form())

    mock_popen.assert_not_called()
    assert read_state(run_id) == State.CANCELED
    assert read_file(run_id, "exit_code") == 138
    assert read_file(run_id, "end_time")


@pytest.mark.asyncio
async def test_post_run_task_deleted_during_download_keeps_deleted_and_removes_exe_dir(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import post_run_task, read_state, resolve_content_path, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000f02"
    create_run_dir(tmp_path, run_id, state="INITIALIZING")

    async def delete_while_downloading(run_id: str, _req: object) -> None:
        write_file(run_id, "state", State.DELETED)
        exe_dir = resolve_content_path(run_id, "exe_dir")
        exe_dir.mkdir(parents=True, exist_ok=True)
        exe_dir.joinpath("late-attachment.txt").write_text("arrived after delete", encoding="utf-8")

    mocker.patch("sapporo.run.download_wf_attachment", side_effect=delete_while_downloading)
    mock_popen = mocker.patch("sapporo.run.Popen")

    await post_run_task(run_id, make_run_request_form())

    mock_popen.assert_not_called()
    assert read_state(run_id) == State.DELETED
    assert not resolve_content_path(run_id, "exe_dir").exists()


@pytest.mark.asyncio
async def test_post_run_task_download_failure_after_cancel_writes_canceled(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import post_run_task, read_state, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000f03"
    create_run_dir(tmp_path, run_id, state="INITIALIZING")

    async def cancel_then_fail(run_id: str, _req: object) -> None:
        write_file(run_id, "state", State.CANCELING)
        msg = "download failed"
        raise RuntimeError(msg)

    mocker.patch("sapporo.run.download_wf_attachment", side_effect=cancel_then_fail)

    await post_run_task(run_id, make_run_request_form())

    assert read_state(run_id) == State.CANCELED


@pytest.mark.asyncio
async def test_post_run_task_registers_run_while_preparing(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    import sapporo.run as run_module
    from sapporo.run import post_run_task

    run_id = "aabbccdd-0000-0000-0000-000000000f04"
    create_run_dir(tmp_path, run_id, state="INITIALIZING")
    seen_during_download: list[bool] = []

    async def record(run_id: str, _req: object) -> None:
        seen_during_download.append(run_id in run_module._PREPARING_RUNS)

    mocker.patch("sapporo.run.download_wf_attachment", side_effect=record)
    mocker.patch("sapporo.run.fork_run")

    await post_run_task(run_id, make_run_request_form())

    assert seen_during_download == [True]
    assert run_id not in run_module._PREPARING_RUNS


def test_reconcile_runs_skips_initializing_run_prepared_by_this_process(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    import sapporo.run as run_module
    from sapporo.run import read_state, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000f06"
    create_run_dir(tmp_path, run_id, state="INITIALIZING")

    run_module._PREPARING_RUNS.add(run_id)
    try:
        reconcile_runs()
    finally:
        run_module._PREPARING_RUNS.discard(run_id)

    assert read_state(run_id) == State.INITIALIZING


# === delete_run_task: index and ownership ===


def test_delete_run_task_keeps_username_file(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import delete_run_task, read_file

    run_id = "aabbccdd-0000-0000-0000-000000000f10"
    create_run_dir(tmp_path, run_id, state="COMPLETE", username="alice")

    delete_run_task(run_id)

    assert read_file(run_id, "username") == "alice"
    assert read_file(run_id, "run_request") is None


def test_delete_run_task_updates_index_to_deleted(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    mocker.patch("sapporo.database.get_config", return_value=AppConfig(run_dir=tmp_path))
    from sapporo.database import Run, get_session, init_db
    from sapporo.run import delete_run_task

    run_id = "aabbccdd-0000-0000-0000-000000000f11"
    create_run_dir(tmp_path, run_id, state="COMPLETE")
    init_db()

    delete_run_task(run_id)

    with get_session() as session:
        from sqlmodel import select

        run = session.exec(select(Run).where(Run.run_id == run_id)).one()
        assert run.state == State.DELETED


# === outputs: symlinks and file names ===


def test_outputs_zip_stream_skips_symlink_outside_run_dir_and_keeps_one_inside(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import outputs_zip_stream, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000f20"
    create_run_dir(tmp_path, run_id, output_files={"result.txt": "hello"})
    outputs_dir = resolve_content_path(run_id, "outputs_dir")
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    (outputs_dir / "leak.txt").symlink_to(secret)
    work_file = resolve_content_path(run_id, "exe_dir") / "work.txt"
    work_file.write_text("work", encoding="utf-8")
    (outputs_dir / "published.txt").symlink_to(work_file)

    stream, content_length = outputs_zip_stream(run_id)
    data = b"".join(stream)

    assert content_length == len(data)
    with zipfile.ZipFile(BytesIO(data)) as zf:
        names = {Path(name).name for name in zf.namelist()}
    assert "result.txt" in names
    assert "published.txt" in names
    assert "leak.txt" not in names


# === ro_crate_zip_stream ===


def _write_crate(run_dir: Path, entities: list[dict[str, Any]]) -> None:
    graph = [
        {"@id": "ro-crate-metadata.json", "@type": "CreativeWork", "about": {"@id": "./"}},
        {"@id": "./", "@type": "Dataset"},
        *entities,
    ]
    crate = {"@context": "https://w3id.org/ro/crate/1.1/context", "@graph": graph}
    run_dir.joinpath("ro-crate-metadata.json").write_text(json.dumps(crate), encoding="utf-8")


def _ro_crate_zip_names(run_id: str) -> set[str]:
    from sapporo.run import ro_crate_zip_stream

    stream, content_length = ro_crate_zip_stream(run_id)
    data = b"".join(stream)
    assert content_length == len(data)
    prefix = f"sapporo_{run_id}_ro_crate/"
    with zipfile.ZipFile(BytesIO(data)) as zf:
        names = zf.namelist()
    assert all(name.startswith(prefix) for name in names)
    return {name.removeprefix(prefix) for name in names}


def test_ro_crate_zip_stream_contains_only_metadata_readme_and_listed_files(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    run_id = "aabbccdd-0000-0000-0000-000000000f40"
    rd = create_run_dir(
        tmp_path,
        run_id,
        username="alice",
        stdout_content="out",
        cmd="docker run",
        output_files={"a.txt": "a", "b.txt": "b"},
    )
    rd.joinpath("run.pid").write_text("123", encoding="utf-8")
    rd.joinpath("README.md").write_text("# crate", encoding="utf-8")
    rd.joinpath("exe", "wf.cwl").write_text("cwlVersion: v1.2", encoding="utf-8")
    _write_crate(
        rd,
        [
            {"@id": "outputs/a.txt", "@type": "File"},
            {"@id": "exe/wf.cwl", "@type": ["File", "SoftwareSourceCode", "ComputationalWorkflow"]},
            {"@id": "stdout.log", "@type": "File"},
            {"@id": "#agent-alice", "@type": "Person"},
        ],
    )

    assert _ro_crate_zip_names(run_id) == {
        "ro-crate-metadata.json",
        "README.md",
        "outputs/a.txt",
        "exe/wf.cwl",
        "stdout.log",
    }


def test_ro_crate_zip_stream_decodes_percent_encoded_ids(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    run_id = "aabbccdd-0000-0000-0000-000000000f41"
    rd = create_run_dir(tmp_path, run_id, output_files={"my report (1).html": "<p/>"})
    _write_crate(rd, [{"@id": "outputs/my%20report%20%281%29.html", "@type": "File"}])

    assert "outputs/my report (1).html" in _ro_crate_zip_names(run_id)


@pytest.mark.parametrize(
    "entity_id",
    [
        "../secret.txt",
        "/etc/hostname",
        "outputs/../state.txt",
        "https://example.com/state.txt",
        "file:///etc/hostname",
        "#state.txt",
        "./",
        "",
    ],
)
def test_ro_crate_zip_stream_skips_ids_that_are_not_paths_in_the_run(
    mocker: "MockerFixture", tmp_path: Path, entity_id: str
) -> None:
    _setup_config(mocker, tmp_path)
    run_id = "aabbccdd-0000-0000-0000-000000000f42"
    rd = create_run_dir(tmp_path, run_id)
    rd.parent.joinpath("secret.txt").write_text("secret", encoding="utf-8")
    _write_crate(rd, [{"@id": entity_id, "@type": "File"}])

    assert _ro_crate_zip_names(run_id) == {"ro-crate-metadata.json"}


def test_ro_crate_zip_stream_follows_symlinks_below_the_run_dir_only_inside_it(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    run_id = "aabbccdd-0000-0000-0000-000000000f43"
    rd = create_run_dir(tmp_path, run_id)
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    rd.joinpath("outputs", "leak.txt").symlink_to(secret)
    work_file = rd.joinpath("exe", "work.txt")
    work_file.write_text("work", encoding="utf-8")
    rd.joinpath("outputs", "published.txt").symlink_to(work_file)
    _write_crate(
        rd,
        [{"@id": "outputs/leak.txt", "@type": "File"}, {"@id": "outputs/published.txt", "@type": "File"}],
    )

    assert _ro_crate_zip_names(run_id) == {"ro-crate-metadata.json", "outputs/published.txt"}


def test_ro_crate_zip_stream_skips_symlinks_directly_under_the_run_dir(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    run_id = "aabbccdd-0000-0000-0000-000000000f44"
    rd = create_run_dir(tmp_path, run_id, username="alice")
    rd.joinpath("run.pid").write_text("123", encoding="utf-8")
    rd.joinpath("README.md").symlink_to(rd.joinpath("username.txt"))
    rd.joinpath("stdout.log").unlink(missing_ok=True)
    rd.joinpath("stdout.log").symlink_to(rd.joinpath("run.pid"))
    _write_crate(rd, [{"@id": "stdout.log", "@type": "File"}])

    assert _ro_crate_zip_names(run_id) == {"ro-crate-metadata.json"}


def test_ro_crate_zip_stream_adds_the_tree_of_a_dataset(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    run_id = "aabbccdd-0000-0000-0000-000000000f45"
    rd = create_run_dir(tmp_path, run_id, output_files={"sub/x.txt": "x", "sub/y/z.txt": "z", "other.txt": "o"})
    _write_crate(rd, [{"@id": "outputs/sub/", "@type": "Dataset"}])

    assert _ro_crate_zip_names(run_id) == {"ro-crate-metadata.json", "outputs/sub/x.txt", "outputs/sub/y/z.txt"}


def test_ro_crate_zip_stream_without_crate_is_empty(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    run_id = "aabbccdd-0000-0000-0000-000000000f46"
    create_run_dir(tmp_path, run_id, state="RUNNING", output_files={"a.txt": "a"})

    assert _ro_crate_zip_names(run_id) == set()


def test_ro_crate_zip_stream_with_failed_generation_contains_only_the_error(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    run_id = "aabbccdd-0000-0000-0000-000000000f47"
    rd = create_run_dir(tmp_path, run_id, output_files={"a.txt": "a"})
    rd.joinpath("ro-crate-metadata.json").write_text('{"@error": "RO-Crate generation failed."}', encoding="utf-8")

    assert _ro_crate_zip_names(run_id) == {"ro-crate-metadata.json"}


@given(st.text())
def test_data_entity_path_is_none_or_a_relative_path_that_stays_below(entity_id: str) -> None:
    from sapporo.run import _data_entity_path

    path = _data_entity_path(entity_id)
    if path is not None:
        assert not path.is_absolute()
        assert path.parts
        assert ".." not in path.parts
        assert all("\0" not in part for part in path.parts)


def test_dump_outputs_list_percent_encodes_file_url(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import dump_outputs_list, read_file, resolve_run_dir

    run_id = "aabbccdd-0000-0000-0000-000000000f21"
    create_run_dir(tmp_path, run_id, output_files={"my report (1).html": "<p/>", "a+b.txt": "plus"})

    dump_outputs_list(resolve_run_dir(run_id))

    outputs = {o["file_name"]: o["file_url"] for o in read_file(run_id, "outputs")}
    assert outputs["my report (1).html"].endswith("/outputs/my%20report%20%281%29.html")
    assert outputs["a+b.txt"].endswith("/outputs/a%2Bb.txt")


def test_resolve_output_file_rejects_traversal_and_outside_symlink(mocker: "MockerFixture", tmp_path: Path) -> None:
    from fastapi import HTTPException

    _setup_config(mocker, tmp_path)
    from sapporo.run import resolve_content_path, resolve_output_file

    run_id = "aabbccdd-0000-0000-0000-000000000f22"
    create_run_dir(tmp_path, run_id, output_files={"ok.txt": "ok"})
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    (resolve_content_path(run_id, "outputs_dir") / "leak.txt").symlink_to(secret)

    assert resolve_output_file(run_id, "ok.txt").read_text(encoding="utf-8") == "ok"
    for bad in ["../state.txt", "/etc/passwd", "leak.txt", "", "a\0b"]:
        with pytest.raises(HTTPException) as exc_info:
            resolve_output_file(run_id, bad)
        assert exc_info.value.status_code == 400, bad


def _publish_symlinked_dirs(tmp_path: Path, run_id: str) -> None:
    """Add outputs/published -> exe/work (inside the run) and outputs/leak -> tmp_path/secret (outside)."""
    from sapporo.run import resolve_content_path

    outputs_dir = resolve_content_path(run_id, "outputs_dir")
    work = resolve_content_path(run_id, "exe_dir") / "work"
    work.mkdir()
    (work / "a.txt").write_text("a", encoding="utf-8")
    (outputs_dir / "published").symlink_to(work)
    secret_dir = tmp_path / "secret"
    secret_dir.mkdir()
    (secret_dir / "s.txt").write_text("s", encoding="utf-8")
    (outputs_dir / "leak").symlink_to(secret_dir)


def test_dump_outputs_list_follows_symlinked_directory_only_inside_run_dir(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import dump_outputs_list, read_file, resolve_run_dir

    run_id = "aabbccdd-0000-0000-0000-000000000f23"
    create_run_dir(tmp_path, run_id, output_files={"result.txt": "hello"})
    _publish_symlinked_dirs(tmp_path, run_id)

    dump_outputs_list(resolve_run_dir(run_id))

    names = {o["file_name"] for o in read_file(run_id, "outputs")}
    assert names == {"result.txt", "published/a.txt"}


def test_outputs_zip_stream_follows_symlinked_directory_only_inside_run_dir(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import outputs_zip_stream

    run_id = "aabbccdd-0000-0000-0000-000000000f24"
    create_run_dir(tmp_path, run_id, output_files={"result.txt": "hello"})
    _publish_symlinked_dirs(tmp_path, run_id)

    stream, content_length = outputs_zip_stream(run_id)
    data = b"".join(stream)

    assert content_length == len(data)
    with zipfile.ZipFile(BytesIO(data)) as zf:
        names = {name.split("/", 1)[1] for name in zf.namelist()}
    assert names == {"result.txt", "published/a.txt"}


def test_dump_outputs_list_rejects_symlinked_runtime_info(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import dump_outputs_list, resolve_content_path, resolve_run_dir

    run_id = "aabbccdd-0000-0000-0000-000000000f25"
    create_run_dir(tmp_path, run_id)
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"run_id": run_id, "base_url": "http://evil"}), encoding="utf-8")
    runtime_info = resolve_content_path(run_id, "runtime_info")
    runtime_info.unlink()
    runtime_info.symlink_to(other)

    with pytest.raises(TypeError):
        dump_outputs_list(resolve_run_dir(run_id))


# === download_wf_attachment (httpx.MockTransport) ===


def _mock_http(mocker: "MockerFixture", handler: "Callable[[httpx.Request], httpx.Response]") -> list[httpx.Request]:
    """Route every request that sapporo.run sends through handler and record the requests."""
    requests: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(record))
    mocker.patch("sapporo.run.httpx.AsyncClient", return_value=client)
    return requests


# An IP literal in a private range: allowed, and checked without a DNS lookup
_ATTACHMENT_URL = "http://127.0.0.1:1/helper.cwl"


def _attachment_request(url: str = _ATTACHMENT_URL) -> Any:
    return make_run_request_form(workflow_attachment_obj=[{"file_name": "helper.cwl", "file_url": url}])


@pytest.mark.asyncio
async def test_download_wf_attachment_writes_a_body_larger_than_one_chunk(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import ATTACHMENT_CHUNK_SIZE, download_wf_attachment, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000023"
    create_run_dir(tmp_path, run_id)
    body = bytes(range(256)) * (2 * ATTACHMENT_CHUNK_SIZE // 256) + b"tail"
    requests = _mock_http(mocker, lambda _request: httpx.Response(200, content=body))

    await download_wf_attachment(run_id, _attachment_request())

    assert (resolve_content_path(run_id, "exe_dir") / "helper.cwl").read_bytes() == body
    assert len(requests) == 1
    assert requests[0].headers["user-agent"].startswith("sapporo/")


@pytest.mark.asyncio
async def test_download_wf_attachment_http_error_raises_exception(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import download_wf_attachment

    run_id = "aabbccdd-0000-0000-0000-000000000025"
    create_run_dir(tmp_path, run_id)
    _mock_http(mocker, lambda _request: httpx.Response(404, text="Not Found"))

    with pytest.raises(Exception, match=r"Failed to download .* 404 Not Found"):
        await download_wf_attachment(run_id, _attachment_request())


@pytest.mark.asyncio
async def test_download_wf_attachment_retries_transport_error_then_succeeds(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import download_wf_attachment, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000090"
    create_run_dir(tmp_path, run_id)
    outcomes: Iterator[httpx.Response | Exception] = iter(
        [httpx.ConnectError("connection reset"), httpx.Response(200, content=b"eventually arrived")]
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    requests = _mock_http(mocker, handler)
    mocker.patch("sapporo.run.asyncio.sleep", new_callable=AsyncMock)

    await download_wf_attachment(run_id, _attachment_request())

    assert len(requests) == 2
    assert (resolve_content_path(run_id, "exe_dir") / "helper.cwl").read_bytes() == b"eventually arrived"


@pytest.mark.asyncio
async def test_download_wf_attachment_retries_retryable_status_then_succeeds(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import download_wf_attachment, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000091"
    create_run_dir(tmp_path, run_id)
    responses = iter(
        [httpx.Response(502, text="Bad Gateway"), httpx.Response(200, content=b"served after the proxy came back")]
    )
    requests = _mock_http(mocker, lambda _request: next(responses))
    mocker.patch("sapporo.run.asyncio.sleep", new_callable=AsyncMock)

    await download_wf_attachment(run_id, _attachment_request())

    assert len(requests) == 2
    assert (resolve_content_path(run_id, "exe_dir") / "helper.cwl").read_bytes() == b"served after the proxy came back"


@pytest.mark.asyncio
async def test_download_wf_attachment_does_not_retry_client_error(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import download_wf_attachment

    run_id = "aabbccdd-0000-0000-0000-000000000092"
    create_run_dir(tmp_path, run_id)
    requests = _mock_http(mocker, lambda _request: httpx.Response(404, text="Not Found"))
    sleep_mock = mocker.patch("sapporo.run.asyncio.sleep", new_callable=AsyncMock)

    with pytest.raises(Exception, match="Failed to download"):
        await download_wf_attachment(run_id, _attachment_request())

    assert len(requests) == 1
    sleep_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_download_wf_attachment_gives_up_after_max_attempts(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import ATTACHMENT_MAX_ATTEMPTS, download_wf_attachment

    run_id = "aabbccdd-0000-0000-0000-000000000093"
    create_run_dir(tmp_path, run_id)

    def refuse(_request: httpx.Request) -> httpx.Response:
        msg = "connection reset"
        raise httpx.ConnectError(msg)

    requests = _mock_http(mocker, refuse)
    mocker.patch("sapporo.run.asyncio.sleep", new_callable=AsyncMock)

    with pytest.raises(Exception, match="Failed to download"):
        await download_wf_attachment(run_id, _attachment_request())

    assert len(requests) == ATTACHMENT_MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_download_wf_attachment_follows_a_redirect_to_an_allowed_address(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import download_wf_attachment, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000094"
    create_run_dir(tmp_path, run_id)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/helper.cwl":
            return httpx.Response(302, headers={"Location": "/moved/helper.cwl"})
        return httpx.Response(200, content=b"moved here")

    requests = _mock_http(mocker, handler)

    await download_wf_attachment(run_id, _attachment_request())

    assert [str(r.url) for r in requests] == [_ATTACHMENT_URL, "http://127.0.0.1:1/moved/helper.cwl"]
    assert (resolve_content_path(run_id, "exe_dir") / "helper.cwl").read_bytes() == b"moved here"


@pytest.mark.asyncio
async def test_download_wf_attachment_blocks_a_redirect_to_a_metadata_address(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import download_wf_attachment

    run_id = "aabbccdd-0000-0000-0000-000000000095"
    create_run_dir(tmp_path, run_id)
    requests = _mock_http(
        mocker, lambda _request: httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
    )

    with pytest.raises(Exception, match=r"Blocked download .* link-local"):
        await download_wf_attachment(run_id, _attachment_request())

    # The metadata address itself is never requested
    assert [str(r.url) for r in requests] == [_ATTACHMENT_URL]


@pytest.mark.asyncio
async def test_download_wf_attachment_blocks_a_metadata_address_before_any_request(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import download_wf_attachment

    run_id = "aabbccdd-0000-0000-0000-000000000096"
    create_run_dir(tmp_path, run_id)
    requests = _mock_http(mocker, lambda _request: httpx.Response(200, content=b"secret"))

    with pytest.raises(Exception, match="Blocked download"):
        await download_wf_attachment(run_id, _attachment_request("http://[fd00:ec2::254]/latest/meta-data/"))

    assert requests == []


@pytest.mark.asyncio
async def test_download_wf_attachment_gives_up_after_too_many_redirects(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import ATTACHMENT_MAX_REDIRECTS, download_wf_attachment

    run_id = "aabbccdd-0000-0000-0000-000000000097"
    create_run_dir(tmp_path, run_id)
    requests = _mock_http(mocker, lambda _request: httpx.Response(302, headers={"Location": "/again"}))

    with pytest.raises(Exception, match=r"Failed to download .* redirects"):
        await download_wf_attachment(run_id, _attachment_request())

    assert len(requests) == ATTACHMENT_MAX_REDIRECTS + 1


@pytest.mark.asyncio
async def test_download_wf_attachment_stops_at_the_next_chunk_after_cancel(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import RunPreparationAbortedError, download_wf_attachment, resolve_content_path, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000f05"
    create_run_dir(tmp_path, run_id, state="INITIALIZING")

    def cancel_then_respond(_request: httpx.Request) -> httpx.Response:
        write_file(run_id, "state", State.CANCELING)
        return httpx.Response(200, content=b"first")

    requests = _mock_http(mocker, cancel_then_respond)
    req = make_run_request_form(
        workflow_attachment_obj=[
            {"file_name": "first.cwl", "file_url": "http://127.0.0.1:1/first.cwl"},
            {"file_name": "second.cwl", "file_url": "http://127.0.0.1:1/second.cwl"},
        ]
    )

    with pytest.raises(RunPreparationAbortedError):
        await download_wf_attachment(run_id, req)

    assert len(requests) == 1
    assert (resolve_content_path(run_id, "exe_dir") / "first.cwl").read_bytes() == b""
    assert not (resolve_content_path(run_id, "exe_dir") / "second.cwl").exists()


# === run.pid written by run.sh ===


def test_reconcile_runs_skips_queued_run_without_pid_that_this_process_is_starting(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    import sapporo.run as run_module
    from sapporo.run import read_state, reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000f30"
    create_run_dir(tmp_path, run_id, state="QUEUED")

    run_module._PREPARING_RUNS.add(run_id)
    try:
        reconcile_runs()
    finally:
        run_module._PREPARING_RUNS.discard(run_id)

    assert read_state(run_id) == State.QUEUED


@pytest.mark.asyncio
async def test_post_run_task_guards_the_run_until_run_sh_writes_run_pid(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    _setup_config(mocker, tmp_path)
    import sapporo.run as run_module
    from sapporo.run import post_run_task, resolve_content_path

    run_id = "aabbccdd-0000-0000-0000-000000000f31"
    create_run_dir(tmp_path, run_id, state="INITIALIZING")
    guarded_when_pid_appeared: list[bool] = []

    def start_and_write_pid(run_id: str) -> Any:
        guarded_when_pid_appeared.append(run_id in run_module._PREPARING_RUNS)
        resolve_content_path(run_id, "pid").write_text("4242", encoding="utf-8")
        process = MagicMock()
        process.poll.return_value = None
        return process

    mocker.patch("sapporo.run.download_wf_attachment", new=AsyncMock())
    mocker.patch("sapporo.run.fork_run", side_effect=start_and_write_pid)

    await post_run_task(run_id, make_run_request_form())

    assert guarded_when_pid_appeared == [True]
    assert run_id not in run_module._PREPARING_RUNS


@pytest.mark.asyncio
async def test_wait_for_run_pid_returns_when_run_sh_exits_without_pid(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import _wait_for_run_pid

    run_id = "aabbccdd-0000-0000-0000-000000000f32"
    create_run_dir(tmp_path, run_id, state="QUEUED")
    process = MagicMock()
    process.poll.return_value = 1

    started = time.monotonic()
    await _wait_for_run_pid(run_id, process)

    assert time.monotonic() - started < 1


@pytest.mark.asyncio
async def test_wait_for_run_pid_gives_up_with_a_warning(
    mocker: "MockerFixture", tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _setup_config(mocker, tmp_path)
    import logging

    from sapporo.run import _wait_for_run_pid

    run_id = "aabbccdd-0000-0000-0000-000000000f33"
    create_run_dir(tmp_path, run_id, state="QUEUED")
    mocker.patch("sapporo.run.RUN_PID_WAIT_SECONDS", 0.2)
    process = MagicMock()
    process.poll.return_value = None

    with caplog.at_level(logging.WARNING, logger="sapporo.run"):
        await _wait_for_run_pid(run_id, process)

    assert "run.pid" in caplog.text


# === run index: sapporo indexes the states that it writes or sees ===


def _indexed_state(run_id: str) -> State | None:
    from sapporo.database import Run, get_session

    with get_session() as session:
        run = session.get(Run, run_id)
        return run.state if run is not None else None


def _indexed_run_dir(tmp_path: Path, run_id: str, state: str) -> Path:
    from sapporo.database import init_db

    rd = create_run_dir(tmp_path, run_id, state=state)
    init_db()
    return rd


def test_reap_run_indexes_the_state_that_run_sh_left(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import _reap_run, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000e01"
    _indexed_run_dir(tmp_path, run_id, "RUNNING")
    process = MagicMock()
    process.wait.side_effect = lambda: write_file(run_id, "state", State.EXECUTOR_ERROR)

    _reap_run(run_id, process)

    process.wait.assert_called_once_with()
    assert _indexed_state(run_id) == State.EXECUTOR_ERROR


def test_fork_run_reaps_run_sh_and_indexes_its_state(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import fork_run

    run_id = "aabbccdd-0000-0000-0000-000000000e02"
    _indexed_run_dir(tmp_path, run_id, "INITIALIZING")
    mock_process = MagicMock()
    mocker.patch("sapporo.run.Popen", return_value=mock_process)

    fork_run(run_id)

    mock_process.wait.assert_called_once_with()
    assert _indexed_state(run_id) == State.QUEUED


@pytest.mark.asyncio
async def test_post_run_task_indexes_running_after_run_sh_started(mocker: "MockerFixture", tmp_path: Path) -> None:
    import asyncio

    _setup_config(mocker, tmp_path)
    from sapporo.run import post_run_task, resolve_content_path, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000e03"
    _indexed_run_dir(tmp_path, run_id, "INITIALIZING")

    def start_run_sh(run_id: str) -> Any:
        write_file(run_id, "state", State.QUEUED)
        resolve_content_path(run_id, "pid").write_text("4242", encoding="utf-8")
        # run.sh writes RUNNING a moment after run.pid
        asyncio.get_running_loop().call_later(0.1, write_file, run_id, "state", State.RUNNING)
        process = MagicMock()
        process.poll.return_value = None
        return process

    mocker.patch("sapporo.run.download_wf_attachment", new=AsyncMock())
    mocker.patch("sapporo.run.fork_run", side_effect=start_run_sh)

    await post_run_task(run_id, make_run_request_form())

    assert _indexed_state(run_id) == State.RUNNING


@pytest.mark.asyncio
async def test_post_run_task_indexes_queued_when_run_sh_leaves_queued(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import post_run_task, resolve_content_path, write_file

    run_id = "aabbccdd-0000-0000-0000-000000000e04"
    _indexed_run_dir(tmp_path, run_id, "INITIALIZING")

    def start_run_sh(run_id: str) -> Any:
        write_file(run_id, "state", State.QUEUED)
        resolve_content_path(run_id, "pid").write_text("4242", encoding="utf-8")
        process = MagicMock()
        process.poll.return_value = None
        return process

    mocker.patch("sapporo.run.RUN_STATE_WAIT_SECONDS", 0.15)
    mocker.patch("sapporo.run.download_wf_attachment", new=AsyncMock())
    mocker.patch("sapporo.run.fork_run", side_effect=start_run_sh)
    started = time.monotonic()

    await post_run_task(run_id, make_run_request_form())

    assert time.monotonic() - started < 2
    assert _indexed_state(run_id) == State.QUEUED


@pytest.mark.asyncio
async def test_post_run_task_failure_indexes_system_error(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import post_run_task

    run_id = "aabbccdd-0000-0000-0000-000000000e05"
    _indexed_run_dir(tmp_path, run_id, "INITIALIZING")
    mocker.patch(
        "sapporo.run.download_wf_attachment", new_callable=AsyncMock, side_effect=RuntimeError("download failed")
    )

    await post_run_task(run_id, make_run_request_form())

    assert _indexed_state(run_id) == State.SYSTEM_ERROR


@pytest.mark.asyncio
async def test_post_run_task_canceled_before_run_sh_indexes_canceled(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import post_run_task

    run_id = "aabbccdd-0000-0000-0000-000000000e06"
    _indexed_run_dir(tmp_path, run_id, "CANCELING")
    mocker.patch("sapporo.run.download_wf_attachment", new=AsyncMock())
    mock_popen = mocker.patch("sapporo.run.Popen")

    await post_run_task(run_id, make_run_request_form())

    mock_popen.assert_not_called()
    assert _indexed_state(run_id) == State.CANCELED


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_code", [None, 0])
async def test_wait_for_run_sh_state_returns_when_state_changed_or_run_sh_exited(
    mocker: "MockerFixture", tmp_path: Path, exit_code: int | None
) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import _wait_for_run_sh_state

    run_id = "aabbccdd-0000-0000-0000-000000000e07"
    # run.sh that is alive has written RUNNING; run.sh that exited left QUEUED
    create_run_dir(tmp_path, run_id, state="RUNNING" if exit_code is None else "QUEUED")
    process = MagicMock()
    process.poll.return_value = exit_code
    mocker.patch("sapporo.run.RUN_STATE_WAIT_SECONDS", 30)
    started = time.monotonic()

    await _wait_for_run_sh_state(run_id, process)

    assert time.monotonic() - started < 2


@pytest.mark.parametrize("state", ["INITIALIZING", "QUEUED", "RUNNING"])
def test_cancel_run_task_indexes_canceling(mocker: "MockerFixture", tmp_path: Path, state: str) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import cancel_run_task

    run_id = "aabbccdd-0000-0000-0000-000000000e08"
    _indexed_run_dir(tmp_path, run_id, state)

    cancel_run_task(run_id)

    assert _indexed_state(run_id) == State.CANCELING


def test_cancel_run_task_of_finished_run_does_not_touch_the_index(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import cancel_run_task

    run_id = "aabbccdd-0000-0000-0000-000000000e09"
    _indexed_run_dir(tmp_path, run_id, "COMPLETE")
    sync = mocker.patch("sapporo.run._sync_run_db")

    cancel_run_task(run_id)

    sync.assert_not_called()


def test_cancel_run_task_succeeds_when_the_index_fails(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import cancel_run_task, read_state

    run_id = "aabbccdd-0000-0000-0000-000000000e10"
    _indexed_run_dir(tmp_path, run_id, "INITIALIZING")
    mocker.patch("sapporo.database.sync_run_db", side_effect=RuntimeError("index is broken"))

    cancel_run_task(run_id)

    assert read_state(run_id) == State.CANCELING


def test_reconcile_runs_indexes_system_error(mocker: "MockerFixture", tmp_path: Path) -> None:
    _setup_config(mocker, tmp_path)
    from sapporo.run import reconcile_runs

    run_id = "aabbccdd-0000-0000-0000-000000000e11"
    _indexed_run_dir(tmp_path, run_id, "RUNNING")

    reconcile_runs()

    assert _indexed_state(run_id) == State.SYSTEM_ERROR


# === run_log_stream ===


def _run_dir_with_stdout(mocker: "MockerFixture", tmp_path: Path, run_id: str, content: bytes) -> Path:
    mock_get_config(mocker, AppConfig(run_dir=tmp_path))
    rd = create_run_dir(tmp_path, run_id, state="RUNNING")
    log = rd / RUN_DIR_STRUCTURE["stdout"]
    log.write_bytes(content)
    return log


def test_run_log_stream_returns_content_and_size(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.run import run_log_stream

    run_id = "aabbccdd-0000-0000-0000-00000000f101"
    _run_dir_with_stdout(mocker, tmp_path, run_id, b"line 1\nline 2\n")

    stream, size = run_log_stream(run_id, "stdout")

    assert size == 14
    assert b"".join(stream) == b"line 1\nline 2\n"


def test_run_log_stream_stops_at_the_size_of_the_call_when_the_log_grows(
    mocker: "MockerFixture", tmp_path: Path
) -> None:
    from sapporo.run import run_log_stream

    run_id = "aabbccdd-0000-0000-0000-00000000f102"
    log = _run_dir_with_stdout(mocker, tmp_path, run_id, b"written before the request\n")

    stream, size = run_log_stream(run_id, "stdout")
    with log.open("ab") as f:
        f.write(b"written after the request\n" * 10000)

    assert size == len(b"written before the request\n")
    assert b"".join(stream) == b"written before the request\n"


def test_run_log_stream_ends_early_when_the_log_is_truncated(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.run import run_log_stream

    run_id = "aabbccdd-0000-0000-0000-00000000f103"
    log = _run_dir_with_stdout(mocker, tmp_path, run_id, b"0123456789")

    stream, size = run_log_stream(run_id, "stdout")
    log.write_bytes(b"01234")

    assert size == 10
    assert b"".join(stream) == b"01234"


def test_run_log_stream_closes_the_file_after_the_last_chunk(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.run import run_log_stream
    from sapporo.utils import open_run_file as real_open_run_file

    run_id = "aabbccdd-0000-0000-0000-00000000f104"
    _run_dir_with_stdout(mocker, tmp_path, run_id, b"content")
    opened: list[Any] = []

    def recording_open_run_file(*args: Any, **kwargs: Any) -> Any:
        f = real_open_run_file(*args, **kwargs)
        opened.append(f)
        return f

    mocker.patch("sapporo.run.open_run_file", side_effect=recording_open_run_file)

    stream, _ = run_log_stream(run_id, "stdout")
    assert [f.closed for f in opened] == [False]
    list(stream)

    assert [f.closed for f in opened] == [True]


@pytest.mark.parametrize("key", ["stdout", "stderr"])
def test_run_log_stream_without_log_file_raises_404(mocker: "MockerFixture", tmp_path: Path, key: str) -> None:
    from fastapi import HTTPException

    from sapporo.run import run_log_stream

    mock_get_config(mocker, AppConfig(run_dir=tmp_path))
    run_id = "aabbccdd-0000-0000-0000-00000000f105"
    create_run_dir(tmp_path, run_id, state="QUEUED")

    with pytest.raises(HTTPException) as exc_info:
        run_log_stream(run_id, key)  # type: ignore[arg-type]

    assert exc_info.value.status_code == 404
