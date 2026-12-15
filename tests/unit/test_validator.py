import contextlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi import HTTPException
from hypothesis import given
from hypothesis import strategies as st

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

from sapporo.schemas import (
    ExecutableWorkflows,
    Organization,
    ServiceInfo,
    ServiceType,
    WorkflowEngineVersion,
    WorkflowTypeVersion,
)
from sapporo.validator import (
    is_safe_wf_engine_param_token,
    validate_run_id,
    validate_run_request,
    validate_wf_engine_param_token,
    validate_wf_engine_type_and_version,
    validate_wf_type_and_version,
)

from .conftest import mock_get_config


def _make_service_info(
    wf_type_versions: dict[str, WorkflowTypeVersion] | None = None,
    wf_engine_versions: dict[str, WorkflowEngineVersion] | None = None,
) -> ServiceInfo:
    return ServiceInfo(
        id="test",
        name="test",
        type=ServiceType(group="org.ga4gh", artifact="wes", version="1.1.0"),
        organization=Organization(name="Test", url="https://example.com"),
        version="1.0.0",
        workflow_type_versions=wf_type_versions
        or {
            "CWL": WorkflowTypeVersion(workflow_type_version=["v1.0", "v1.1"]),
            "WDL": WorkflowTypeVersion(workflow_type_version=["1.0"]),
        },
        supported_wes_versions=["1.1.0"],
        supported_filesystem_protocols=["http"],
        workflow_engine_versions=wf_engine_versions
        or {
            "cwltool": WorkflowEngineVersion(workflow_engine_version=["3.1"]),
            "nextflow": WorkflowEngineVersion(workflow_engine_version=["22.04"]),
        },
        default_workflow_engine_parameters=[],
        system_state_counts={},
        auth_instructions_url="https://example.com/auth",
        tags={},
    )


# === validate_wf_type_and_version ===


def test_validate_wf_type_and_version_with_valid_type_and_version(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    wf_type, wf_version = validate_wf_type_and_version("CWL", "v1.0")
    assert wf_type == "CWL"
    assert wf_version == "v1.0"


def test_validate_wf_type_and_version_with_invalid_type_raises_400(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    with pytest.raises(HTTPException) as exc_info:
        validate_wf_type_and_version("INVALID", "v1.0")
    assert exc_info.value.status_code == 400


def test_validate_wf_type_and_version_with_none_version_raises_400(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    with pytest.raises(HTTPException) as exc_info:
        validate_wf_type_and_version("CWL", None)
    assert exc_info.value.status_code == 400


# === validate_wf_engine_type_and_version ===


def test_validate_wf_engine_type_and_version_with_valid_engine(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    engine, version = validate_wf_engine_type_and_version("cwltool", "3.1")
    assert engine == "cwltool"
    assert version == "3.1"


def test_validate_wf_engine_type_and_version_with_invalid_engine_raises_400(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    with pytest.raises(HTTPException) as exc_info:
        validate_wf_engine_type_and_version("INVALID", "1.0")
    assert exc_info.value.status_code == 400


def test_validate_wf_engine_type_and_version_with_none_version_returns_none(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    engine, version = validate_wf_engine_type_and_version("cwltool", None)
    assert engine == "cwltool"
    assert version is None


# === validate_run_id ===


def test_validate_run_id_with_nonexistent_run_raises_404(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.config import AppConfig

    app_config = AppConfig(run_dir=tmp_path)
    mock_get_config(mocker, app_config)

    with pytest.raises(HTTPException) as exc_info:
        validate_run_id("00000000-0000-0000-0000-000000000000", None)
    assert exc_info.value.status_code == 404


def test_validate_run_id_with_existing_run_succeeds(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.config import AppConfig

    app_config = AppConfig(run_dir=tmp_path)
    mock_get_config(mocker, app_config)

    run_id = "abcd1234-5678-9012-3456-789012345678"
    run_dir = tmp_path.joinpath(run_id[:2]).joinpath(run_id)
    run_dir.mkdir(parents=True)

    validate_run_id(run_id, None)  # Should not raise


def test_validate_run_id_with_wrong_username_raises_403(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.config import AppConfig

    app_config = AppConfig(run_dir=tmp_path)
    mock_get_config(mocker, app_config)

    run_id = "abcd1234-5678-9012-3456-789012345678"
    run_dir = tmp_path.joinpath(run_id[:2]).joinpath(run_id)
    run_dir.mkdir(parents=True)

    # Write username file
    username_file = run_dir.joinpath("username.txt")
    username_file.write_text("owner-user", encoding="utf-8")

    with pytest.raises(HTTPException) as exc_info:
        validate_run_id(run_id, "other-user")
    assert exc_info.value.status_code == 403


def test_validate_run_id_with_none_username_skips_ownership_check(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.config import AppConfig

    app_config = AppConfig(run_dir=tmp_path)
    mock_get_config(mocker, app_config)

    run_id = "abcd1234-5678-9012-3456-789012345678"
    run_dir = tmp_path.joinpath(run_id[:2]).joinpath(run_id)
    run_dir.mkdir(parents=True)

    username_file = run_dir.joinpath("username.txt")
    username_file.write_text("owner-user", encoding="utf-8")

    validate_run_id(run_id, None)  # Should not raise even though username file exists


# === validate_run_request ===


def test_validate_run_request_with_invalid_json_params_raises_error(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=type("EWF", (), {"workflows": []})(),
    )

    from sapporo.validator import validate_run_request

    with pytest.raises(HTTPException) as exc_info:
        validate_run_request(
            wf_params="{invalid json",
            wf_type="CWL",
            wf_type_version="v1.0",
            tags=None,
            wf_engine="cwltool",
            wf_engine_version="3.1",
            wf_engine_parameters=None,
            wf_url="https://example.com/wf.cwl",
            wf_attachment=[],
            wf_attachment_obj=None,
        )
    assert exc_info.value.status_code == 400


def test_validate_run_request_with_restricted_wf_url_raises_400(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())

    from sapporo.schemas import ExecutableWorkflows

    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=["https://allowed.com/wf.cwl"]),
    )

    from sapporo.validator import validate_run_request

    with pytest.raises(HTTPException) as exc_info:
        validate_run_request(
            wf_params=None,
            wf_type="CWL",
            wf_type_version="v1.0",
            tags=None,
            wf_engine="cwltool",
            wf_engine_version="3.1",
            wf_engine_parameters=None,
            wf_url="https://not-allowed.com/wf.cwl",
            wf_attachment=[],
            wf_attachment_obj=None,
        )
    assert exc_info.value.status_code == 400


# === validate_run_request: normal cases ===


def test_validate_run_request_with_all_none_optionals_returns_defaults(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=[]),
    )

    result = validate_run_request(
        wf_params=None,
        wf_type="CWL",
        wf_type_version="v1.0",
        tags=None,
        wf_engine="cwltool",
        wf_engine_version="3.1",
        wf_engine_parameters=None,
        wf_url="https://example.com/wf.cwl",
        wf_attachment=[],
        wf_attachment_obj=None,
    )

    assert result.workflow_params == {}
    assert result.tags == {}
    assert result.workflow_engine_parameters is None
    assert result.workflow_url == "https://example.com/wf.cwl"
    assert result.workflow_attachment_obj == []
    assert result.workflow_attachment == []
    assert result.workflow_type == "CWL"
    assert result.workflow_type_version == "v1.0"
    assert result.workflow_engine == "cwltool"
    assert result.workflow_engine_version == "3.1"


def test_validate_run_request_with_json_strings_parses_correctly(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=[]),
    )

    result = validate_run_request(
        wf_params='{"input": "file.txt"}',
        wf_type="CWL",
        wf_type_version="v1.0",
        tags='{"project": "genomics"}',
        wf_engine="cwltool",
        wf_engine_version="3.1",
        wf_engine_parameters='{"--debug": "true"}',
        wf_url="https://example.com/wf.cwl",
        wf_attachment=[],
        wf_attachment_obj='[{"file_name": "test.txt", "file_url": "https://example.com/test.txt"}]',
    )

    assert result.workflow_params == {"input": "file.txt"}
    assert result.tags == {"project": "genomics"}
    assert result.workflow_engine_parameters == {"--debug": "true"}
    assert result.workflow_url == "https://example.com/wf.cwl"
    assert len(result.workflow_attachment_obj) == 1
    assert result.workflow_attachment_obj[0].file_name == "test.txt"
    assert result.workflow_attachment_obj[0].file_url == "https://example.com/test.txt"


@pytest.mark.parametrize(
    "file_url",
    ["ftp://example.com/a.txt", "file:///etc/hostname", "s3://bucket/a.txt", "/abs/a.txt", "a.txt", ""],
)
def test_validate_run_request_rejects_attachment_obj_url_that_is_not_http(
    mocker: "MockerFixture", file_url: str
) -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch("sapporo.validator.create_executable_wfs", return_value=ExecutableWorkflows(workflows=[]))

    with pytest.raises(HTTPException) as exc_info:
        validate_run_request(
            wf_params=None,
            wf_type="CWL",
            wf_type_version="v1.0",
            tags=None,
            wf_engine="cwltool",
            wf_engine_version=None,
            wf_engine_parameters=None,
            wf_url="https://example.com/wf.cwl",
            wf_attachment=[],
            wf_attachment_obj=json.dumps(
                [
                    {"file_name": "ok.txt", "file_url": "https://example.com/ok.txt"},
                    {"file_name": "a.txt", "file_url": file_url},
                ]
            ),
        )
    assert exc_info.value.status_code == 400
    assert "file_url" in str(exc_info.value.detail)


@pytest.mark.parametrize("file_url", ["http://example.com/a.txt", "https://example.com/a.txt", "HTTPS://example.com/a"])
def test_validate_run_request_accepts_http_and_https_attachment_obj_url(mocker: "MockerFixture", file_url: str) -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch("sapporo.validator.create_executable_wfs", return_value=ExecutableWorkflows(workflows=[]))

    result = validate_run_request(
        wf_params=None,
        wf_type="CWL",
        wf_type_version="v1.0",
        tags=None,
        wf_engine="cwltool",
        wf_engine_version=None,
        wf_engine_parameters=None,
        wf_url="https://example.com/wf.cwl",
        wf_attachment=[],
        wf_attachment_obj=json.dumps([{"file_name": "a.txt", "file_url": file_url}]),
    )

    assert result.workflow_attachment_obj[0].file_url == file_url


def test_validate_run_request_with_empty_executable_wfs_allows_any_url(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=[]),
    )

    result = validate_run_request(
        wf_params=None,
        wf_type="CWL",
        wf_type_version="v1.0",
        tags=None,
        wf_engine="cwltool",
        wf_engine_version="3.1",
        wf_engine_parameters=None,
        wf_url="https://any-url.com/anything.cwl",
        wf_attachment=[],
        wf_attachment_obj=None,
    )

    assert result.workflow_url == "https://any-url.com/anything.cwl"


def test_validate_run_request_with_registered_wf_url_succeeds(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=["https://registered.com/wf.cwl"]),
    )

    result = validate_run_request(
        wf_params=None,
        wf_type="CWL",
        wf_type_version="v1.0",
        tags=None,
        wf_engine="cwltool",
        wf_engine_version="3.1",
        wf_engine_parameters=None,
        wf_url="https://registered.com/wf.cwl",
        wf_attachment=[],
        wf_attachment_obj=None,
    )

    assert result.workflow_url == "https://registered.com/wf.cwl"


@pytest.mark.parametrize("wf_engine_parameters", ['{"--debug": "true"}', "{}"])
def test_validate_run_request_with_registered_wf_url_and_engine_parameters_raises_400(
    mocker: "MockerFixture", wf_engine_parameters: str
) -> None:
    from fastapi import HTTPException

    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=["https://registered.com/wf.cwl"]),
    )

    with pytest.raises(HTTPException) as exc_info:
        validate_run_request(
            wf_params=None,
            wf_type="CWL",
            wf_type_version="v1.0",
            tags=None,
            wf_engine="cwltool",
            wf_engine_version=None,
            wf_engine_parameters=wf_engine_parameters,
            wf_url="https://registered.com/wf.cwl",
            wf_attachment=[],
            wf_attachment_obj=None,
        )

    assert exc_info.value.status_code == 400
    assert "workflow_engine_parameters" in str(exc_info.value.detail)


def test_validate_run_request_with_empty_executable_wfs_allows_engine_parameters(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=[]),
    )

    result = validate_run_request(
        wf_params=None,
        wf_type="CWL",
        wf_type_version="v1.0",
        tags=None,
        wf_engine="cwltool",
        wf_engine_version=None,
        wf_engine_parameters='{"--debug": "true"}',
        wf_url="https://anything.example.com/wf.cwl",
        wf_attachment=[],
        wf_attachment_obj=None,
    )

    assert result.workflow_engine_parameters == {"--debug": "true"}


# === validate_run_request: JSON parse error cases ===


def test_validate_run_request_with_invalid_tags_json_raises_error(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=[]),
    )

    with pytest.raises(HTTPException) as exc_info:
        validate_run_request(
            wf_params=None,
            wf_type="CWL",
            wf_type_version="v1.0",
            tags="{invalid}",
            wf_engine="cwltool",
            wf_engine_version="3.1",
            wf_engine_parameters=None,
            wf_url="https://example.com/wf.cwl",
            wf_attachment=[],
            wf_attachment_obj=None,
        )
    assert exc_info.value.status_code == 400


def test_validate_run_request_with_invalid_wf_engine_parameters_json_raises_error(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=[]),
    )

    with pytest.raises(HTTPException) as exc_info:
        validate_run_request(
            wf_params=None,
            wf_type="CWL",
            wf_type_version="v1.0",
            tags=None,
            wf_engine="cwltool",
            wf_engine_version="3.1",
            wf_engine_parameters="{not-json}",
            wf_url="https://example.com/wf.cwl",
            wf_attachment=[],
            wf_attachment_obj=None,
        )
    assert exc_info.value.status_code == 400


def test_validate_run_request_with_invalid_wf_attachment_obj_json_raises_error(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=[]),
    )

    with pytest.raises(HTTPException) as exc_info:
        validate_run_request(
            wf_params=None,
            wf_type="CWL",
            wf_type_version="v1.0",
            tags=None,
            wf_engine="cwltool",
            wf_engine_version="3.1",
            wf_engine_parameters=None,
            wf_url="https://example.com/wf.cwl",
            wf_attachment=[],
            wf_attachment_obj="[not valid json",
        )
    assert exc_info.value.status_code == 400


# === validate_run_request: required field rejection ===


def test_validate_run_request_with_none_workflow_url_raises_400(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=[]),
    )

    with pytest.raises(HTTPException) as exc_info:
        validate_run_request(
            wf_params=None,
            wf_type="CWL",
            wf_type_version="v1.0",
            tags=None,
            wf_engine="cwltool",
            wf_engine_version="3.1",
            wf_engine_parameters=None,
            wf_url=None,
            wf_attachment=[],
            wf_attachment_obj=None,
        )
    assert exc_info.value.status_code == 400


def test_validate_run_request_with_empty_workflow_url_raises_400(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=[]),
    )

    with pytest.raises(HTTPException) as exc_info:
        validate_run_request(
            wf_params=None,
            wf_type="CWL",
            wf_type_version="v1.0",
            tags=None,
            wf_engine="cwltool",
            wf_engine_version="3.1",
            wf_engine_parameters=None,
            wf_url="",
            wf_attachment=[],
            wf_attachment_obj=None,
        )
    assert exc_info.value.status_code == 400


def test_validate_run_request_with_none_workflow_type_version_raises_400(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch(
        "sapporo.validator.create_executable_wfs",
        return_value=ExecutableWorkflows(workflows=[]),
    )

    with pytest.raises(HTTPException) as exc_info:
        validate_run_request(
            wf_params=None,
            wf_type="CWL",
            wf_type_version=None,
            tags=None,
            wf_engine="cwltool",
            wf_engine_version="3.1",
            wf_engine_parameters=None,
            wf_url="https://example.com/wf.cwl",
            wf_attachment=[],
            wf_attachment_obj=None,
        )
    assert exc_info.value.status_code == 400


# === validate_wf_type_and_version: edge cases ===


def test_validate_wf_type_and_version_with_empty_version_list_and_none_raises_400(mocker: "MockerFixture") -> None:
    si = _make_service_info(
        wf_type_versions={
            "CWL": WorkflowTypeVersion(workflow_type_version=[]),
        },
    )
    mocker.patch("sapporo.validator.create_service_info", return_value=si)

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_type_and_version("CWL", None)
    assert exc_info.value.status_code == 400


def test_validate_wf_type_and_version_with_none_version_list_and_none_raises_400(mocker: "MockerFixture") -> None:
    si = _make_service_info(
        wf_type_versions={
            "CWL": WorkflowTypeVersion(workflow_type_version=None),
        },
    )
    mocker.patch("sapporo.validator.create_service_info", return_value=si)

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_type_and_version("CWL", None)
    assert exc_info.value.status_code == 400


def test_validate_wf_type_and_version_with_explicit_version_returns_it(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())

    wf_type, wf_version = validate_wf_type_and_version("CWL", "v1.1")

    assert wf_type == "CWL"
    assert wf_version == "v1.1"
    assert isinstance(wf_type, str)
    assert isinstance(wf_version, str)


# === validate_wf_engine_type_and_version: edge cases ===


def test_validate_wf_engine_type_and_version_with_empty_version_list_returns_none(
    mocker: "MockerFixture",
) -> None:
    si = _make_service_info(
        wf_engine_versions={
            "cwltool": WorkflowEngineVersion(workflow_engine_version=[]),
        },
    )
    mocker.patch("sapporo.validator.create_service_info", return_value=si)

    engine, version = validate_wf_engine_type_and_version("cwltool", None)

    assert engine == "cwltool"
    assert version is None


def test_validate_wf_engine_type_and_version_with_none_version_list_returns_none(
    mocker: "MockerFixture",
) -> None:
    si = _make_service_info(
        wf_engine_versions={
            "cwltool": WorkflowEngineVersion(workflow_engine_version=None),
        },
    )
    mocker.patch("sapporo.validator.create_service_info", return_value=si)

    engine, version = validate_wf_engine_type_and_version("cwltool", None)

    assert engine == "cwltool"
    assert version is None


def test_validate_wf_engine_type_and_version_with_explicit_version_returns_it(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())

    engine, version = validate_wf_engine_type_and_version("nextflow", "22.04")

    assert engine == "nextflow"
    assert version == "22.04"
    assert isinstance(engine, str)
    assert isinstance(version, str)


# === validate_wf_type_and_version, validate_wf_engine_type_and_version: names in the error message ===


def test_validate_wf_type_and_version_with_invalid_type_names_the_types_as_a_list(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_type_and_version("INVALID", "v1.0")

    assert str(exc_info.value.detail).endswith("['CWL', 'WDL']")


def test_validate_wf_engine_type_and_version_with_invalid_engine_names_the_engines_as_a_list(
    mocker: "MockerFixture",
) -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_engine_type_and_version("INVALID", None)

    assert str(exc_info.value.detail).endswith("['cwltool', 'nextflow']")


# === validate_wf_type_and_version: versions that service-info lists ===


@pytest.mark.parametrize("wf_type_version", ["v1.0", "v1.1"])
def test_validate_wf_type_and_version_with_each_listed_version_returns_it(
    mocker: "MockerFixture", wf_type_version: str
) -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())

    assert validate_wf_type_and_version("CWL", wf_type_version) == ("CWL", wf_type_version)


@pytest.mark.parametrize(
    "wf_type_version",
    [
        "999.999",
        "v1.2",
        "1.0",
        "V1.0",
        "v1",
        "v1.0.0",
        " v1.0",
        "v1.0 ",
        "v1.0\n",
        "v1.0,v1.1",
        "['v1.0', 'v1.1']",
    ],
)
def test_validate_wf_type_and_version_with_unlisted_version_raises_400(
    mocker: "MockerFixture", wf_type_version: str
) -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_type_and_version("CWL", wf_type_version)

    assert exc_info.value.status_code == 400
    assert "Invalid workflow_type_version" in str(exc_info.value.detail)


def test_validate_wf_type_and_version_with_version_of_another_type_raises_400(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_type_and_version("WDL", "v1.0")

    assert exc_info.value.status_code == 400


def test_validate_wf_type_and_version_with_unlisted_version_names_the_listed_versions(
    mocker: "MockerFixture",
) -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_type_and_version("CWL", "999.999")

    detail = str(exc_info.value.detail)
    assert "999.999" in detail
    assert "v1.0" in detail
    assert "v1.1" in detail


@pytest.mark.parametrize("listed_versions", [[], None])
def test_validate_wf_type_and_version_with_empty_version_list_raises_400_for_every_version(
    mocker: "MockerFixture", listed_versions: list[str] | None
) -> None:
    si = _make_service_info(
        wf_type_versions={"CWL": WorkflowTypeVersion(workflow_type_version=listed_versions)},
    )
    mocker.patch("sapporo.validator.create_service_info", return_value=si)

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_type_and_version("CWL", "v1.0")

    assert exc_info.value.status_code == 400
    assert "Invalid workflow_type_version" in str(exc_info.value.detail)


@given(wf_type_version=st.one_of(st.text(), st.sampled_from(["v1.0", "v1.1", "1.0"])))
def test_validate_wf_type_and_version_pbt_accepts_only_listed_versions(wf_type_version: str) -> None:
    from unittest.mock import patch

    with patch("sapporo.validator.create_service_info", return_value=_make_service_info()):
        if wf_type_version in ("v1.0", "v1.1"):
            assert validate_wf_type_and_version("CWL", wf_type_version) == ("CWL", wf_type_version)
        else:
            with pytest.raises(HTTPException) as exc_info:
                validate_wf_type_and_version("CWL", wf_type_version)
            assert exc_info.value.status_code == 400


# === validate_wf_engine_type_and_version: versions that service-info lists ===


@pytest.mark.parametrize("wf_engine_version", ["999", "22.04", "3.1.0", "v3.1", "3", " 3.1", "3.1 ", "3.1\n"])
def test_validate_wf_engine_type_and_version_with_unlisted_version_raises_400(
    mocker: "MockerFixture", wf_engine_version: str
) -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_engine_type_and_version("cwltool", wf_engine_version)

    assert exc_info.value.status_code == 400
    assert "Invalid workflow_engine_version" in str(exc_info.value.detail)


def test_validate_wf_engine_type_and_version_with_unlisted_version_names_the_listed_versions(
    mocker: "MockerFixture",
) -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_engine_type_and_version("cwltool", "999")

    detail = str(exc_info.value.detail)
    assert "999" in detail
    assert "3.1" in detail
    assert "22.04" not in detail


@pytest.mark.parametrize("listed_versions", [[], None])
def test_validate_wf_engine_type_and_version_with_empty_version_list_raises_400_for_every_version(
    mocker: "MockerFixture", listed_versions: list[str] | None
) -> None:
    si = _make_service_info(
        wf_engine_versions={"cwltool": WorkflowEngineVersion(workflow_engine_version=listed_versions)},
    )
    mocker.patch("sapporo.validator.create_service_info", return_value=si)

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_engine_type_and_version("cwltool", "3.1")

    assert exc_info.value.status_code == 400
    assert "Invalid workflow_engine_version" in str(exc_info.value.detail)


def test_validate_wf_engine_type_and_version_with_empty_string_version_is_accepted(mocker: "MockerFixture") -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())

    engine, version = validate_wf_engine_type_and_version("cwltool", "")

    assert engine == "cwltool"
    assert not version


def test_validate_wf_engine_type_and_version_with_listed_version_of_default_engine_raises_400(
    mocker: "MockerFixture",
) -> None:
    service_info = _make_service_info().model_copy(update={"default_workflow_engines": {"CWL": "cwltool"}})
    mocker.patch("sapporo.validator.create_service_info", return_value=service_info)

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_engine_type_and_version(None, "3.1", "CWL")

    assert exc_info.value.status_code == 400
    assert "workflow_engine is required" in str(exc_info.value.detail)


@given(wf_engine_version=st.one_of(st.none(), st.text(), st.sampled_from(["3.1", "22.04"])))
def test_validate_wf_engine_type_and_version_pbt_accepts_only_listed_versions(wf_engine_version: str | None) -> None:
    from unittest.mock import patch

    with patch("sapporo.validator.create_service_info", return_value=_make_service_info()):
        if not wf_engine_version or wf_engine_version == "3.1":
            assert validate_wf_engine_type_and_version("cwltool", wf_engine_version) == ("cwltool", wf_engine_version)
        else:
            with pytest.raises(HTTPException) as exc_info:
                validate_wf_engine_type_and_version("cwltool", wf_engine_version)
            assert exc_info.value.status_code == 400


# === validate_run_request: versions that service-info lists ===


@pytest.mark.parametrize(
    ("field", "value", "expected_msg"),
    [
        ("wf_type_version", "999.999", "Invalid workflow_type_version"),
        ("wf_engine_version", "999", "Invalid workflow_engine_version"),
    ],
)
def test_validate_run_request_with_unlisted_version_raises_400(
    mocker: "MockerFixture", field: str, value: str, expected_msg: str
) -> None:
    mocker.patch("sapporo.validator.create_service_info", return_value=_make_service_info())
    mocker.patch("sapporo.validator.create_executable_wfs", return_value=ExecutableWorkflows(workflows=[]))
    kwargs: dict[str, Any] = {
        "wf_params": None,
        "wf_type": "CWL",
        "wf_type_version": "v1.0",
        "tags": None,
        "wf_engine": "cwltool",
        "wf_engine_version": "3.1",
        "wf_engine_parameters": None,
        "wf_url": "https://example.com/wf.cwl",
        "wf_attachment": [],
        "wf_attachment_obj": None,
    }
    kwargs[field] = value

    with pytest.raises(HTTPException) as exc_info:
        validate_run_request(**kwargs)

    assert exc_info.value.status_code == 400
    assert expected_msg in str(exc_info.value.detail)


# === validate_run_id: additional edge cases ===


def test_validate_run_id_with_matching_username_succeeds(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.config import AppConfig

    app_config = AppConfig(run_dir=tmp_path)
    mock_get_config(mocker, app_config)

    run_id = "abcd1234-5678-9012-3456-789012345678"
    run_dir = tmp_path.joinpath(run_id[:2]).joinpath(run_id)
    run_dir.mkdir(parents=True)

    username_file = run_dir.joinpath("username.txt")
    username_file.write_text("alice", encoding="utf-8")

    validate_run_id(run_id, "alice")  # Should not raise


def test_validate_run_id_uses_first_two_chars_as_directory_prefix(mocker: "MockerFixture", tmp_path: Path) -> None:
    from sapporo.config import AppConfig

    app_config = AppConfig(run_dir=tmp_path)
    mock_get_config(mocker, app_config)

    run_id = "ff001234-5678-9012-3456-789012345678"
    expected_dir = tmp_path / "ff" / run_id
    expected_dir.mkdir(parents=True)

    validate_run_id(run_id, None)  # Should find via run_id[:2] prefix

    # Verify a different prefix does not exist
    wrong_dir = tmp_path / "ab" / run_id
    assert not wrong_dir.exists()


# === validate_wf_engine_param_token ===


@pytest.mark.parametrize(
    "safe_value",
    [
        "--outdir",
        "/tmp/out",
        "--threads=4",
        "-w=/work/dir",
        "key:value",
        "file.txt",
        "~user",
        "@tag",
        "+extra",
        "a,b,c",
        "value with spaces",
        "'single-quoted'",
        '"double-quoted"',
    ],
)
def test_validate_wf_engine_param_token_accepts_safe_values(safe_value: str) -> None:
    validate_wf_engine_param_token(safe_value)  # Should not raise


@pytest.mark.parametrize(
    "dangerous_value",
    [
        "; rm -rf /",
        "$(whoami)",
        "`id`",
        "foo | bar",
        "a && b",
        "val$HOME",
        "cmd()",
        "{a,b}",
        "echo!",
        "line1\nline2",
        "line1\rline2",
        "null\x00byte",
    ],
)
def test_validate_wf_engine_param_token_rejects_dangerous_values(dangerous_value: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        validate_wf_engine_param_token(dangerous_value)
    assert exc_info.value.status_code == 400


@given(st.text())
def test_validate_wf_engine_param_token_always_accepts_or_rejects(value: str) -> None:
    with contextlib.suppress(HTTPException):
        validate_wf_engine_param_token(value)


@given(st.text(alphabet=st.sampled_from(";|&$`(){}!\n\r\x00 -_=/.,:'\"~@+aZ09")))
def test_is_safe_wf_engine_param_token_agrees_with_validate(value: str) -> None:
    try:
        validate_wf_engine_param_token(value)
    except HTTPException:
        rejected = True
    else:
        rejected = False
    assert is_safe_wf_engine_param_token(value) is not rejected


# === validate_run_request: values with the wrong shape ===


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("wf_params", "[1]"),
        ("tags", '{"a": 1}'),
        ("wf_engine_parameters", '{"--cores": 1}'),
        ("wf_attachment_obj", "{}"),
    ],
)
def test_validate_run_request_wrong_shape_returns_400(field: str, value: str) -> None:
    from fastapi import HTTPException

    from sapporo.validator import validate_run_request

    kwargs: dict[str, Any] = {
        "wf_params": None,
        "wf_type": "CWL",
        "wf_type_version": "v1.0",
        "tags": None,
        "wf_engine": "cwltool",
        "wf_engine_version": None,
        "wf_engine_parameters": None,
        "wf_url": "https://example.com/wf.cwl",
        "wf_attachment": [],
        "wf_attachment_obj": None,
    }
    kwargs[field] = value

    with pytest.raises(HTTPException) as exc_info:
        validate_run_request(**kwargs)

    assert exc_info.value.status_code == 400


# === validate_wf_engine_type_and_version: request without workflow_engine ===


def _service_info_with_default_engines(default_engines: dict[str, str]) -> ServiceInfo:
    return _make_service_info().model_copy(update={"default_workflow_engines": default_engines})


@pytest.mark.parametrize("wf_engine", [None, ""])
def test_validate_wf_engine_type_and_version_without_engine_returns_default_engine_of_type(
    mocker: "MockerFixture", wf_engine: str | None
) -> None:
    service_info = _service_info_with_default_engines({"CWL": "cwltool", "WDL": "nextflow"})
    mocker.patch("sapporo.validator.create_service_info", return_value=service_info)

    assert validate_wf_engine_type_and_version(wf_engine, None, "WDL") == ("nextflow", None)


def test_validate_wf_engine_type_and_version_with_engine_ignores_default_engine(mocker: "MockerFixture") -> None:
    service_info = _service_info_with_default_engines({"CWL": "cwltool"})
    mocker.patch("sapporo.validator.create_service_info", return_value=service_info)

    assert validate_wf_engine_type_and_version("nextflow", "22.04", "CWL") == ("nextflow", "22.04")


@pytest.mark.parametrize("wf_type", ["WDL", None, ""])
def test_validate_wf_engine_type_and_version_without_engine_and_default_raises_400(
    mocker: "MockerFixture", wf_type: str | None
) -> None:
    service_info = _service_info_with_default_engines({"CWL": "cwltool"})
    mocker.patch("sapporo.validator.create_service_info", return_value=service_info)

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_engine_type_and_version(None, None, wf_type)

    assert exc_info.value.status_code == 400
    assert "workflow_engine is required" in str(exc_info.value.detail)


@pytest.mark.parametrize("wf_engine", [None, ""])
def test_validate_wf_engine_type_and_version_with_version_but_without_engine_raises_400(
    mocker: "MockerFixture", wf_engine: str | None
) -> None:
    service_info = _service_info_with_default_engines({"CWL": "cwltool"})
    mocker.patch("sapporo.validator.create_service_info", return_value=service_info)

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_engine_type_and_version(wf_engine, "3.1", "CWL")

    assert exc_info.value.status_code == 400
    assert "workflow_engine_version" in str(exc_info.value.detail)


def test_validate_wf_engine_type_and_version_with_default_engine_that_is_not_supported_raises_400(
    mocker: "MockerFixture",
) -> None:
    service_info = _service_info_with_default_engines({"CWL": "no-such-engine"})
    mocker.patch("sapporo.validator.create_service_info", return_value=service_info)

    with pytest.raises(HTTPException) as exc_info:
        validate_wf_engine_type_and_version(None, None, "CWL")

    assert exc_info.value.status_code == 400
    assert "Invalid workflow_engine" in str(exc_info.value.detail)


def test_validate_run_request_without_engine_stores_default_engine(mocker: "MockerFixture") -> None:
    from sapporo.schemas import ExecutableWorkflows

    service_info = _service_info_with_default_engines({"CWL": "cwltool"})
    mocker.patch("sapporo.validator.create_service_info", return_value=service_info)
    mocker.patch("sapporo.validator.create_executable_wfs", return_value=ExecutableWorkflows(workflows=[]))

    result = validate_run_request(
        wf_params=None,
        wf_type="CWL",
        wf_type_version="v1.0",
        tags=None,
        wf_engine=None,
        wf_engine_version=None,
        wf_engine_parameters=None,
        wf_url="https://example.com/wf.cwl",
        wf_attachment=[],
        wf_attachment_obj=None,
    )

    assert result.workflow_engine == "cwltool"


# === validate_run_id: values that are not a UUID ===


@pytest.mark.parametrize(
    "run_id",
    [
        "",
        "..",
        "does-not-exist",
        "../../etc/passwd",
        "aabbccdd-0000-0000-0000-00000000000",
        "aabbccdd-0000-0000-0000-0000000000001",
        "aabbccdd_0000_0000_0000_000000000000",
        "aabbccdd-0000-0000-0000-00000000000g",
        "aabbccdd-0000-0000-0000-000000000000\n",
    ],
)
def test_validate_run_id_that_is_not_a_uuid_raises_404(mocker: "MockerFixture", tmp_path: Path, run_id: str) -> None:
    from sapporo.config import AppConfig

    # A directory that a path built from the value would reach must not make the run exist
    tmp_path.joinpath("do", "does-not-exist").mkdir(parents=True)
    mock_get_config(mocker, AppConfig(run_dir=tmp_path))

    with pytest.raises(HTTPException) as exc_info:
        validate_run_id(run_id, None)

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == f"Run ID {run_id} not found."


@given(run_id=st.one_of(st.text(max_size=60), st.uuids().map(str)))
def test_validate_run_id_pbt_unknown_id_always_raises_404(run_id: str) -> None:
    import tempfile
    from unittest.mock import patch

    from sapporo.config import AppConfig

    with (
        tempfile.TemporaryDirectory() as tmp,
        patch("sapporo.validator.get_config", return_value=AppConfig(run_dir=Path(tmp))),
        pytest.raises(HTTPException) as exc_info,
    ):
        validate_run_id(run_id, None)

    assert exc_info.value.status_code == 404
