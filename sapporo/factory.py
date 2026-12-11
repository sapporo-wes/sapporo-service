import json
from functools import cache
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import TypeAdapter

from sapporo.config import GA4GH_WES_SPEC_VERSION, SAPPORO_WES_SPEC_VERSION, RunDirStructureKeys, get_config
from sapporo.schemas import (
    DefaultWorkflowEngineParameter,
    ExecutableWorkflows,
    Log,
    Organization,
    OutputObject,
    OutputsListResponse,
    RunLog,
    RunRequest,
    RunStatus,
    RunSummary,
    ServiceInfo,
    ServiceType,
    WorkflowEngineVersion,
    WorkflowTypeVersion,
)
from sapporo.utils import normalize_time_str, now_str, open_run_file, sapporo_version


@cache
def create_service_info() -> ServiceInfo:
    """Create ServiceInfo object from service_info file and default values.

    Do not validate the service_info file.
    Because if the field does not exist, the default value is used, and the field value is validated when the ServiceInfo is instantiated.

    To enable caching, `system_state_counts` is set to an empty dict.
    """
    app_config = get_config()
    service_info_path = app_config.service_info
    with service_info_path.open(mode="r", encoding="utf-8") as f:
        file_obj: dict[str, Any] = json.load(f)

    wf_type_versions = TypeAdapter(dict[str, WorkflowTypeVersion]).validate_python(
        file_obj.get("workflow_type_versions", {})
    )
    wf_engine_versions = TypeAdapter(dict[str, WorkflowEngineVersion]).validate_python(
        file_obj.get("workflow_engine_versions", {})
    )
    # The file groups the parameters by engine name, and the response is the flat array of WES
    default_wf_engine_params = [
        param.model_copy(update={"workflow_engine": wf_engine})
        for wf_engine, params in TypeAdapter(dict[str, list[DefaultWorkflowEngineParameter]])
        .validate_python(file_obj.get("default_workflow_engine_parameters", {}))
        .items()
        for param in params
    ]
    default_wf_engines = TypeAdapter(dict[str, str]).validate_python(file_obj.get("default_workflow_engines", {}))

    now = now_str()

    return ServiceInfo(
        id=file_obj.get("id", "sapporo-service"),
        name=file_obj.get("name", "sapporo-service"),
        type=ServiceType(
            group=file_obj.get("type", {}).get("group", "org.ga4gh"),
            artifact=file_obj.get("type", {}).get("artifact", "wes"),
            version=file_obj.get("type", {}).get("version", GA4GH_WES_SPEC_VERSION),
        ),
        description=file_obj.get("description", "The instance of the Sapporo-WES."),
        organization=Organization(
            name=file_obj.get("organization", {}).get("name", "Sapporo-WES Project Team"),
            url=file_obj.get("organization", {}).get("url", "https://github.com/orgs/sapporo-wes/people"),
        ),
        contactUrl=file_obj.get("contactUrl", "https://github.com/sapporo-wes/sapporo-service/issues"),
        documentationUrl=file_obj.get(
            "documentationUrl", "https://github.com/sapporo-wes/sapporo-service/blob/main/README.md"
        ),
        createdAt=file_obj.get("createdAt", now),
        updatedAt=file_obj.get("updatedAt", now),
        version=file_obj.get("version", sapporo_version()),
        environment=file_obj.get("environment"),
        workflow_type_versions=wf_type_versions,
        supported_wes_versions=file_obj.get(
            "supported_wes_versions", [GA4GH_WES_SPEC_VERSION, f"sapporo-wes-{SAPPORO_WES_SPEC_VERSION}"]
        ),
        supported_filesystem_protocols=file_obj.get("supported_filesystem_protocols", ["http", "https", "file"]),
        workflow_engine_versions=wf_engine_versions,
        default_workflow_engine_parameters=default_wf_engine_params,
        default_workflow_engines=default_wf_engines,
        system_state_counts={},  # Empty dict to enable caching
        auth_instructions_url=file_obj.get(
            "auth_instructions_url", "https://github.com/sapporo-wes/sapporo-service/blob/main/README.md#authentication"
        ),
        tags=file_obj.get("tags", {}),
    )


def _read_time(run_id: str, key: RunDirStructureKeys) -> str | None:
    """Read start_time or end_time of a run. None when the file is missing or empty."""
    from sapporo.run_io import read_file

    time_str: str | None = read_file(run_id, key)
    return normalize_time_str(time_str) if time_str else None


def _read_outputs(run_id: str) -> dict[str, OutputObject] | None:
    """Read outputs.json, a list of file_name and file_url, as the outputs object of a response.

    None when the run has not written the list. An item without both strings is left out.
    """
    from sapporo.run_io import read_file

    outputs = read_file(run_id, "outputs")
    if not isinstance(outputs, list):
        return None
    result: dict[str, OutputObject] = {}
    for output in outputs:
        if not isinstance(output, dict):
            continue
        file_name, file_url = output.get("file_name"), output.get("file_url")
        if isinstance(file_name, str) and isinstance(file_url, str):
            result[file_name] = OutputObject(location=file_url, basename=PurePosixPath(file_name).name)
    return result


def _log_url(run_id: str, key: Literal["stdout", "stderr"]) -> str | None:
    """Return the URL of the endpoint that serves stdout.log or stderr.log of a run.

    None when the run directory has no such log, so that the URL of a response can be fetched.
    """
    from sapporo.run_io import resolve_content_path

    f = open_run_file(resolve_content_path(run_id, key), binary=True)
    if f is None:
        return None
    f.close()
    return f"{get_config().base_url}/runs/{run_id}/logs/{key}"


def _read_system_logs(run_id: str) -> list[str] | None:
    """Read system_logs.json as a list of strings.

    The file is expected to hold a list of strings. Content of another shape is kept as text, so that
    a file that a run left half-written or that a custom run.sh wrote does not fail the request.
    """
    from sapporo.run_io import read_file

    content = read_file(run_id, "system_logs")
    if content is None or content == "":
        return None
    if not isinstance(content, list):
        return [content if isinstance(content, str) else json.dumps(content)]
    return [item if isinstance(item, str) else json.dumps(item) for item in content]


def create_run_log(run_id: str) -> RunLog:
    from sapporo.run_io import read_file, read_state

    # Use local var. for type hint
    request: RunRequest | None = read_file(run_id, "run_request")

    return RunLog(
        run_id=run_id,
        request=request,
        state=read_state(run_id),
        run_log=create_log(run_id),
        task_logs_url=None,  # not used
        task_logs=None,  # not used
        outputs=_read_outputs(run_id),
    )


def create_log(run_id: str) -> Log:
    from sapporo.run_io import read_file

    # Use local var. for type hint
    cmd: list[str] | None = read_file(run_id, "cmd")
    start_time = _read_time(run_id, "start_time")
    end_time = _read_time(run_id, "end_time")
    exit_code: int | None = read_file(run_id, "exit_code")
    system_logs = _read_system_logs(run_id)

    return Log(
        name=None,  # not used
        cmd=cmd,
        start_time=start_time,
        end_time=end_time,
        stdout=_log_url(run_id, "stdout"),
        stderr=_log_url(run_id, "stderr"),
        exit_code=exit_code,
        system_logs=system_logs,
    )


def create_run_status(run_id: str) -> RunStatus:
    from sapporo.run_io import read_state

    return RunStatus(run_id=run_id, state=read_state(run_id))


def create_run_summary(run_id: str) -> RunSummary:
    from sapporo.run_io import read_file, read_state

    start_time = _read_time(run_id, "start_time")
    end_time = _read_time(run_id, "end_time")
    # Use local var. for type hint
    run_request: RunRequest | None = read_file(run_id, "run_request")
    if run_request is None:
        tags: dict[str, str] = {}
    elif run_request.tags is None:
        tags = {}
    else:
        tags = run_request.tags

    return RunSummary(
        run_id=run_id,
        state=read_state(run_id),
        start_time=start_time,
        end_time=end_time,
        tags=tags,
    )


def create_outputs_list_response(run_id: str) -> OutputsListResponse:
    return OutputsListResponse(outputs=_read_outputs(run_id) or {})


@cache
def create_executable_wfs() -> ExecutableWorkflows:
    executable_wfs_path = get_config().executable_workflows
    if executable_wfs_path.exists():
        with executable_wfs_path.open(mode="r", encoding="utf-8") as f:
            return ExecutableWorkflows.model_validate_json(f.read())
    else:
        return ExecutableWorkflows(workflows=[])


def create_ro_crate_response(run_id: str) -> dict[str, Any]:
    from sapporo.exceptions import raise_not_found
    from sapporo.run_io import read_file

    ro_crate: dict[str, Any] | None = read_file(run_id, "ro_crate")
    if ro_crate is None:
        raise_not_found("ro-crate-metadata", run_id)

    return ro_crate
