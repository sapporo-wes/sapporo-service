import asyncio
import json
import shutil
from typing import Literal, cast
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import ValidationError

from sapporo.auth import (
    MeResponse,
    TokenResponse,
    auth_depends_factory,
    create_access_token,
    decode_token,
    extract_username,
    is_create_token_endpoint_enabled,
    resolve_username,
)
from sapporo.config import GA4GH_WES_SPEC, SAPPORO_WES_SPEC_VERSION
from sapporo.database import (
    add_run_db,
    count_runs_db,
    db_runs_to_run_summaries,
    index_observed_state,
    index_observed_summaries,
    list_runs_db,
    system_state_counts,
)
from sapporo.exceptions import raise_bad_request, raise_not_found
from sapporo.factory import (
    create_executable_wfs,
    create_outputs_list_response,
    create_ro_crate_response,
    create_run_log,
    create_run_status,
    create_run_summary,
    create_service_info,
)
from sapporo.run import (
    bulk_delete_run_tasks,
    cancel_run_task,
    delete_run_task,
    outputs_zip_stream,
    post_run_task,
    prepare_run_dir,
    resolve_content_path,
    resolve_output_file,
    resolve_run_dir,
    ro_crate_zip_stream,
    run_log_stream,
)
from sapporo.schemas import (
    BulkDeleteResponse,
    ExecutableWorkflows,
    OutputsListResponse,
    RunId,
    RunListResponse,
    RunLog,
    RunRequestForm,
    RunRequestJson,
    RunStatus,
    RunSummary,
    ServiceInfo,
    State,
    TaskListResponse,
    TaskLog,
)
from sapporo.utils import secure_filepath
from sapporo.validator import validate_run_id, validate_run_request

router = APIRouter()

TAG_WES = "GA4GH WES"
TAG_EXT = "sapporo Extension"
TAG_AUTH = "Authentication"

_EXT = f"**sapporo-wes-{SAPPORO_WES_SPEC_VERSION} extension:**"


@router.get(
    "/service-info",
    tags=[TAG_WES],
    summary=GA4GH_WES_SPEC["paths"]["/service-info"]["get"]["summary"],
    description=GA4GH_WES_SPEC["paths"]["/service-info"]["get"]["description"]
    + f"""\n
{_EXT}

- `system_state_counts` is counted from the run index. The index can be behind the run directories.
- When authentication is enabled and a valid token is provided, `system_state_counts` shows only the runs belonging to the authenticated user.
- `default_workflow_engines` names, for each workflow type, the workflow engine that runs a request without `workflow_engine`.
""",
    response_model=ServiceInfo,
    response_model_exclude_none=True,
)
async def get_service_info(
    token: str | None = auth_depends_factory(optional=True),
) -> ServiceInfo:
    username = await resolve_username(token)
    # create_service_info() is cached, so the per-request counts go into a copy
    return create_service_info().model_copy(update={"system_state_counts": system_state_counts(username)})


@router.get(
    "/runs",
    tags=[TAG_WES],
    summary=GA4GH_WES_SPEC["paths"]["/runs"]["get"]["summary"],
    description=GA4GH_WES_SPEC["paths"]["/runs"]["get"]["description"]
    + f"""\n
{_EXT}

- This endpoint answers from the run index. The index can be behind the run directories.
- To read the current state of a run, use `GET /runs/{{run_id}}` or `GET /runs/{{run_id}}/status`, or use the `latest=true` query parameter.
""",
    response_model=RunListResponse,
    response_model_exclude_none=True,
)
async def list_runs(
    page_size: int = Query(
        10,
        ge=1,
        le=1000,
        description=GA4GH_WES_SPEC["paths"]["/runs"]["get"]["parameters"][0]["description"],
    ),
    page_token: str | None = Query(
        None,
        description=GA4GH_WES_SPEC["paths"]["/runs"]["get"]["parameters"][1]["description"],
    ),
    sort_order: Literal["asc", "desc"] = Query(
        "desc",
        description=f"{_EXT} Sort order of the runs based on start_time.",
    ),
    state: State | None = Query(
        None,
        description=f'{_EXT} Filter the runs based on the state (e.g., "COMPLETE", "RUNNING", etc.).',
    ),
    run_ids: list[str] | None = Query(
        None,
        description=f"{_EXT} A list of run IDs to retrieve specific runs.",
    ),
    latest: bool | None = Query(
        False,
        description=f"{_EXT} If True, read each listed run from its run directory instead of the run index.",
    ),
    tags: list[str] | None = Query(
        None,
        description=f"{_EXT} Filter by tag key:value pairs (AND logic). Each value should be in 'key:value' format.",
    ),
    token: str | None = auth_depends_factory(),
) -> RunListResponse:
    username = await resolve_username(token)

    def read_page() -> tuple[list[RunSummary], str, int]:
        db_runs, next_page_token = list_runs_db(page_size, page_token, sort_order, state, run_ids, username, tags)
        if not latest:
            return db_runs_to_run_summaries(db_runs), next_page_token, count_runs_db(state, run_ids, username, tags)

        runs = [create_run_summary(run.run_id) for run in db_runs]
        stale_runs = [run for db_run, run in zip(db_runs, runs, strict=True) if run.state != db_run.state]
        if stale_runs:
            index_observed_summaries(stale_runs)
            if state is not None:
                # The state filter ran on the rows that were stale, so the page is selected again
                db_runs, next_page_token = list_runs_db(
                    page_size, page_token, sort_order, state, run_ids, username, tags
                )
                runs = [run for run in map(create_run_summary, (r.run_id for r in db_runs)) if run.state == state]
        return runs, next_page_token, count_runs_db(state, run_ids, username, tags)

    # The index queries and up to page_size run directory reads block, so they run off the event loop
    runs, next_page_token, total_runs = await asyncio.to_thread(read_page)
    return RunListResponse(
        runs=runs,
        next_page_token=next_page_token,
        total_runs=total_runs,
    )


@router.post(
    "/runs",
    tags=[TAG_WES],
    summary=GA4GH_WES_SPEC["paths"]["/runs"]["post"]["summary"],
    description=GA4GH_WES_SPEC["paths"]["/runs"]["post"]["description"]
    + f"""\n
{_EXT}

- Added a field `workflow_attachment_obj`. With this field, download files from remote locations directly to the execution directory.
- `workflow_type`, `workflow_type_version` and `workflow_url` are required.
- If `workflow_engine` is omitted, the service uses the workflow engine that `default_workflow_engines` of `GET /service-info` gives for the workflow type.
- Supports `application/json` request body in addition to `multipart/form-data`.
- When `executable_workflows.json` lists workflows, `workflow_engine_parameters` is rejected with 400 and the `default_workflow_engine_parameters` of the service are used.
""",
    response_model=RunId,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["workflow_type", "workflow_type_version", "workflow_url"],
                        "properties": {
                            "workflow_params": {
                                "type": "string",
                                "description": GA4GH_WES_SPEC["components"]["schemas"]["RunRequest"]["properties"][
                                    "workflow_params"
                                ]["description"],
                            },
                            "workflow_type": {
                                "type": "string",
                                "description": GA4GH_WES_SPEC["components"]["schemas"]["RunRequest"]["properties"][
                                    "workflow_type"
                                ]["description"]
                                + f" Optional in original WES 1.1.0, but required in sapporo-wes-{SAPPORO_WES_SPEC_VERSION}.",
                            },
                            "workflow_type_version": {
                                "type": "string",
                                "description": GA4GH_WES_SPEC["components"]["schemas"]["RunRequest"]["properties"][
                                    "workflow_type_version"
                                ]["description"]
                                + f" Optional in original WES 1.1.0, but required in sapporo-wes-{SAPPORO_WES_SPEC_VERSION}.",
                            },
                            "tags": {
                                "type": "string",
                                "description": "JSON-encoded key-value map of arbitrary metadata tags for the run.",
                            },
                            "workflow_engine": {
                                "type": "string",
                                "description": GA4GH_WES_SPEC["components"]["schemas"]["RunRequest"]["properties"][
                                    "workflow_engine"
                                ]["description"],
                            },
                            "workflow_engine_version": {
                                "type": "string",
                                "description": GA4GH_WES_SPEC["components"]["schemas"]["RunRequest"]["properties"][
                                    "workflow_engine_version"
                                ]["description"],
                            },
                            "workflow_engine_parameters": {
                                "type": "string",
                                "description": "JSON-encoded additional parameters for the workflow engine.",
                            },
                            "workflow_url": {
                                "type": "string",
                                "description": GA4GH_WES_SPEC["components"]["schemas"]["RunRequest"]["properties"][
                                    "workflow_url"
                                ]["description"]
                                + f" Optional in original WES 1.1.0, but required in sapporo-wes-{SAPPORO_WES_SPEC_VERSION}.",
                            },
                            "workflow_attachment": {
                                "type": "array",
                                "items": {"type": "string", "format": "binary"},
                                "description": "Files to upload to the execution directory.",
                            },
                            "workflow_attachment_obj": {
                                "type": "string",
                                "description": f'{_EXT} JSON-encoded file objects to download to the execution directory. e.g., [{{"file_name": "path/to/file", "file_url": "https://example.com/path/to/file"}}]',
                            },
                        },
                    },
                },
                "application/json": {
                    "schema": {"$ref": "#/components/schemas/RunRequestJson"},
                },
            },
        }
    },
)
async def run_workflow(
    request: Request,
    background_tasks: BackgroundTasks,
    token: str | None = auth_depends_factory(),
) -> RunId:
    username = await resolve_username(token)
    run_id = str(uuid4())

    try:
        run_request = await _prepare_run(request, run_id, username)
    except HTTPException:
        # A rejected request must not leave a half-written run directory behind
        shutil.rmtree(resolve_run_dir(run_id), ignore_errors=True)
        raise

    await asyncio.to_thread(lambda: add_run_db(create_run_summary(run_id), username))
    background_tasks.add_task(post_run_task, run_id, run_request)
    return RunId(run_id=run_id)


async def _prepare_run(request: Request, run_id: str, username: str | None) -> RunRequestForm:
    """Validate the request body (JSON or multipart form) and prepare the run directory."""
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            body = await request.json()
        except json.JSONDecodeError:
            raise_bad_request("Invalid JSON body.")
        if not isinstance(body, dict):
            raise_bad_request("JSON body must be an object.")
        try:
            json_req = RunRequestJson.model_validate(body)
        except ValidationError as e:
            raise_bad_request(f"Invalid request body: {e.errors(include_url=False)}")
        run_request = validate_run_request(
            json.dumps(json_req.workflow_params) if json_req.workflow_params is not None else None,
            json_req.workflow_type,
            json_req.workflow_type_version,
            json.dumps(json_req.tags) if json_req.tags is not None else None,
            json_req.workflow_engine,
            json_req.workflow_engine_version,
            json.dumps(json_req.workflow_engine_parameters)
            if json_req.workflow_engine_parameters is not None
            else None,
            json_req.workflow_url,
            [],
            json.dumps([obj.model_dump() for obj in json_req.workflow_attachment_obj])
            if json_req.workflow_attachment_obj
            else None,
        )
        await asyncio.to_thread(prepare_run_dir, run_id, run_request, username)
        return run_request

    async with request.form() as form:
        run_request = validate_run_request(
            str(form.get("workflow_params")) if form.get("workflow_params") is not None else None,
            str(form.get("workflow_type", "")),
            str(form.get("workflow_type_version")) if form.get("workflow_type_version") is not None else None,
            str(form.get("tags")) if form.get("tags") is not None else None,
            str(form.get("workflow_engine")) if form.get("workflow_engine") is not None else None,
            str(form.get("workflow_engine_version")) if form.get("workflow_engine_version") is not None else None,
            str(form.get("workflow_engine_parameters")) if form.get("workflow_engine_parameters") is not None else None,
            str(form.get("workflow_url")) if form.get("workflow_url") is not None else None,
            cast("list[UploadFile]", form.getlist("workflow_attachment")),
            str(form.get("workflow_attachment_obj")) if form.get("workflow_attachment_obj") is not None else None,
        )
        await asyncio.to_thread(prepare_run_dir, run_id, run_request, username)
        return run_request


@router.get(
    "/runs/{run_id}",
    tags=[TAG_WES],
    summary=GA4GH_WES_SPEC["paths"]["/runs/{run_id}"]["get"]["summary"],
    description=GA4GH_WES_SPEC["paths"]["/runs/{run_id}"]["get"]["description"]
    + f"""\n
{_EXT}

- Always check the contents of the run dir and return the latest state of the run.
- `outputs` has one entry for each output file. The key is the path of the file relative to the outputs directory.
- `run_log.stdout` and `run_log.stderr` are the URLs of `GET /runs/{{run_id}}/logs/stdout` and `GET /runs/{{run_id}}/logs/stderr`. A log that the run has not written has no key.
""",
    response_model=RunLog,
    response_model_exclude_none=True,
)
async def get_run_log(
    run_id: str,
    token: str | None = auth_depends_factory(),
) -> RunLog:
    username = await resolve_username(token)
    validate_run_id(run_id, username)

    def read_run_log() -> RunLog:
        run_log = create_run_log(run_id)
        index_observed_state(run_id, run_log.state)
        return run_log

    # Reads the engine logs, so it runs off the event loop
    return await asyncio.to_thread(read_run_log)


@router.get(
    "/runs/{run_id}/status",
    tags=[TAG_WES],
    summary=GA4GH_WES_SPEC["paths"]["/runs/{run_id}/status"]["get"]["summary"],
    description=GA4GH_WES_SPEC["paths"]["/runs/{run_id}/status"]["get"]["description"]
    + f"""\n
{_EXT}

- Always check the contents of the run dir and return the latest state of the run.
""",
    response_model=RunStatus,
    response_model_exclude_none=True,
)
async def get_run_status(
    run_id: str,
    token: str | None = auth_depends_factory(),
) -> RunStatus:
    username = await resolve_username(token)
    validate_run_id(run_id, username)

    def read_run_status() -> RunStatus:
        run_status = create_run_status(run_id)
        index_observed_state(run_id, run_status.state)
        return run_status

    # Reads the run directory and the index, so it runs off the event loop
    return await asyncio.to_thread(read_run_status)


@router.get(
    "/runs/{run_id}/tasks",
    tags=[TAG_WES],
    summary=GA4GH_WES_SPEC["paths"]["/runs/{run_id}/tasks"]["get"]["summary"],
    description=GA4GH_WES_SPEC["paths"]["/runs/{run_id}/tasks"]["get"]["description"]
    + f"""\n
{_EXT}

- The service does not record a log for each task, so `task_logs` is always empty.
""",
    response_model=TaskListResponse,
    response_model_exclude_none=True,
)
async def list_tasks(
    run_id: str,
    page_size: int | None = Query(
        None,
        description=GA4GH_WES_SPEC["paths"]["/runs/{run_id}/tasks"]["get"]["parameters"][1]["description"],
    ),
    page_token: str | None = Query(
        None,
        description=GA4GH_WES_SPEC["paths"]["/runs/{run_id}/tasks"]["get"]["parameters"][2]["description"],
    ),
    token: str | None = auth_depends_factory(),
) -> TaskListResponse:
    username = await resolve_username(token)
    validate_run_id(run_id, username)

    return TaskListResponse(task_logs=[], next_page_token="")


@router.get(
    "/runs/{run_id}/tasks/{task_id}",
    tags=[TAG_WES],
    summary=GA4GH_WES_SPEC["paths"]["/runs/{run_id}/tasks/{task_id}"]["get"]["summary"],
    description=GA4GH_WES_SPEC["paths"]["/runs/{run_id}/tasks/{task_id}"]["get"]["description"]
    + f"""\n
{_EXT}

- The service does not record a log for each task, so this endpoint returns 404 for every task ID.
""",
    response_model=TaskLog,
    response_model_exclude_none=True,
)
async def get_task(
    run_id: str,
    task_id: str,
    token: str | None = auth_depends_factory(),
) -> TaskLog:
    username = await resolve_username(token)
    validate_run_id(run_id, username)

    raise_not_found("Task ID", task_id)


@router.post(
    "/runs/{run_id}/cancel",
    tags=[TAG_WES],
    summary=GA4GH_WES_SPEC["paths"]["/runs/{run_id}/cancel"]["post"]["summary"],
    description=GA4GH_WES_SPEC["paths"]["/runs/{run_id}/cancel"]["post"]["description"],
    response_model=RunId,
)
async def cancel_run(
    run_id: str,
    background_tasks: BackgroundTasks,
    token: str | None = auth_depends_factory(),
) -> RunId:
    username = await resolve_username(token)
    validate_run_id(run_id, username)
    background_tasks.add_task(cancel_run_task, run_id)

    return RunId(run_id=run_id)


# === sapporo-wes-2.0.0 extension ===


@router.delete(
    "/runs",
    tags=[TAG_EXT],
    summary="DeleteRuns",
    description=f"""\
{_EXT}
Delete multiple runs and their associated files in bulk.
Each run is processed the same way as `DELETE /runs/{{run_id}}`:
if a run is in progress, it will be canceled first, then its contents will be deleted.
""",
    response_model=BulkDeleteResponse,
)
async def delete_runs(
    background_tasks: BackgroundTasks,
    run_ids: list[str] = Query(..., description="Run IDs to delete."),
    token: str | None = auth_depends_factory(),
) -> BulkDeleteResponse:
    username = await resolve_username(token)
    for rid in run_ids:
        validate_run_id(rid, username)
    background_tasks.add_task(bulk_delete_run_tasks, list(run_ids))

    return BulkDeleteResponse(run_ids=run_ids)


@router.delete(
    "/runs/{run_id}",
    tags=[TAG_EXT],
    summary="DeleteRun",
    description=f"""\
{_EXT}
Delete the run and associated files.
If the run is in progress, it will be canceled first.
Then, the run directory contents will be deleted, but `state.txt`, `start_time.txt`, `end_time.txt`, and `username.txt` will not be deleted.
This is because the information that the run has been deleted should be retained: the run stays listed with state `DELETED`.
""",
    response_model=RunId,
)
async def delete_run(
    run_id: str,
    background_tasks: BackgroundTasks,
    token: str | None = auth_depends_factory(),
) -> RunId:
    username = await resolve_username(token)
    validate_run_id(run_id, username)
    background_tasks.add_task(delete_run_task, run_id)

    return RunId(run_id=run_id)


@router.get(
    "/executable-workflows",
    tags=[TAG_EXT],
    summary="ListExecutableWorkflows",
    description=f"""\
{_EXT}
Return the list of workflows that can be executed in this service.
If `workflows: []`, it indicates that there are no restrictions, and any workflow can be executed.
If `workflows` contains workflow urls, only those workflows can be executed.
""",
)
def list_executable_wfs() -> ExecutableWorkflows:
    return create_executable_wfs()


@router.get(
    "/runs/{run_id}/outputs",
    tags=[TAG_EXT],
    summary="ListRunOutputs",
    description=f"{_EXT} List the output files of a run. When download=true, returns all outputs as a ZIP archive.",
    response_model=None,
    responses={
        200: {
            "description": "JSON: the output files, keyed by file path. ZIP (when download=true): archive of all outputs.",
            "content": {
                "application/json": {
                    "schema": {"$ref": "#/components/schemas/OutputsListResponse"},
                    "example": {
                        "outputs": {
                            "output.txt": {
                                "class": "File",
                                "location": "http://localhost:1122/ga4gh/wes/v1/runs/abc123/outputs/output.txt",
                                "basename": "output.txt",
                            }
                        }
                    },
                },
                "application/zip": {
                    "schema": {"type": "string", "format": "binary"},
                },
            },
        }
    },
)
async def get_run_outputs_list(
    run_id: str,
    download: bool = Query(
        False,
        description="Download all outputs as a zip file.",
    ),
    name: str | None = Query(
        None,
        description=f"{_EXT} Custom name for the ZIP download. "
        "Sets both the download file name ({name}.zip) and the root directory inside the ZIP. "
        "Default: sapporo_{run_id}_outputs. Ignored when download=false.",
    ),
    token: str | None = auth_depends_factory(),
) -> OutputsListResponse | StreamingResponse:
    username = await resolve_username(token)
    validate_run_id(run_id, username)
    if download:
        if not resolve_content_path(run_id, "outputs_dir").is_dir():
            raise_not_found("Outputs of run", run_id)
        sanitized_name = str(secure_filepath(name)) if name else f"sapporo_{run_id}_outputs"
        stream, content_length = await asyncio.to_thread(outputs_zip_stream, run_id, sanitized_name)
        return StreamingResponse(
            stream,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{sanitized_name}.zip"',
                "Content-Length": str(content_length),
            },
        )
    return await asyncio.to_thread(create_outputs_list_response, run_id)


@router.get(
    "/runs/{run_id}/outputs/{path:path}",
    tags=[TAG_EXT],
    summary="DownloadRunOutput",
    description=f"{_EXT} Download a specific output file from a run. The path is a key of `outputs` in `GET /runs/{{run_id}}/outputs`. A symlink is followed only when its target is inside the run directory.",
    response_model=None,
    responses={
        200: {
            "description": "File content",
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def get_run_outputs(
    run_id: str,
    path: str,
    token: str | None = auth_depends_factory(),
) -> FileResponse:
    username = await resolve_username(token)
    validate_run_id(run_id, username)
    return FileResponse(resolve_output_file(run_id, path))


_LOG_RESPONSES: dict[int | str, dict[str, object]] = {
    200: {
        "description": "The log as plain text",
        "content": {"text/plain": {"schema": {"type": "string"}}},
    }
}


def _log_description(stream_name: str, field: str) -> str:
    return (
        f"{_EXT} Get the {stream_name} of the workflow engine as plain text. `run_log.{field}` of "
        "`GET /runs/{run_id}` is the URL of this endpoint. For a running run, the response is the log up to "
        "the time of the request. Returns 404 when the run has not written the log."
    )


async def _run_log_response(run_id: str, key: Literal["stdout", "stderr"], token: str | None) -> StreamingResponse:
    username = await resolve_username(token)
    validate_run_id(run_id, username)
    stream, content_length = await asyncio.to_thread(run_log_stream, run_id, key)
    return StreamingResponse(stream, media_type="text/plain", headers={"Content-Length": str(content_length)})


@router.get(
    "/runs/{run_id}/logs/stdout",
    tags=[TAG_EXT],
    summary="DownloadRunStdout",
    description=_log_description("standard output", "stdout"),
    response_model=None,
    responses=_LOG_RESPONSES,
)
async def get_run_stdout(
    run_id: str,
    token: str | None = auth_depends_factory(),
) -> StreamingResponse:
    return await _run_log_response(run_id, "stdout", token)


@router.get(
    "/runs/{run_id}/logs/stderr",
    tags=[TAG_EXT],
    summary="DownloadRunStderr",
    description=_log_description("standard error", "stderr"),
    response_model=None,
    responses=_LOG_RESPONSES,
)
async def get_run_stderr(
    run_id: str,
    token: str | None = auth_depends_factory(),
) -> StreamingResponse:
    return await _run_log_response(run_id, "stderr", token)


@router.get(
    "/runs/{run_id}/ro-crate",
    tags=[TAG_EXT],
    summary="DownloadRO-Crate",
    description=f"{_EXT} Get the RO-Crate metadata (ro-crate-metadata.json) of a run. When download=true, returns the entire Crate as a ZIP archive.",
    response_model=None,
    responses={
        200: {
            "description": "JSON-LD: RO-Crate metadata. ZIP (when download=true): archive of the entire Crate.",
            "content": {
                "application/ld+json": {
                    "schema": {"type": "object"},
                },
                "application/zip": {
                    "schema": {"type": "string", "format": "binary"},
                },
            },
        }
    },
)
async def get_run_ro_crate(
    run_id: str,
    download: bool = Query(
        False,
        description="Download the entire Crate as a zip file.",
    ),
    token: str | None = auth_depends_factory(),
) -> JSONResponse | StreamingResponse:
    username = await resolve_username(token)
    validate_run_id(run_id, username)
    if download:
        stream, content_length = await asyncio.to_thread(ro_crate_zip_stream, run_id)
        return StreamingResponse(
            stream,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="sapporo_{run_id}_ro_crate.zip"',
                "Content-Length": str(content_length),
            },
        )
    return JSONResponse(
        content=await asyncio.to_thread(create_ro_crate_response, run_id),
        media_type="application/ld+json",
    )


@router.post(
    "/token",
    tags=[TAG_AUTH],
    summary="CreateToken",
    description=f"""\
{_EXT}

Authenticate user and create an access token.

This endpoint supports both authentication modes:

- **Sapporo IdP mode**: Authenticates against local user credentials defined in `auth_config.json`.
  Passwords are verified using Argon2 hash comparison.
- **External IdP mode (confidential client)**: Forwards credentials to the external IdP's token endpoint.

When authentication is disabled, this endpoint returns 400.

The returned JWT token should be included in subsequent requests using the `Authorization: Bearer <token>` header.

**Security notes:**
- Tokens have a configurable expiration time (default: 24 hours, max: 168 hours)
- All tokens include `iat` (issued at) and `exp` (expiration) claims
- Passwords are never logged or stored in plaintext
""",
    response_model=TokenResponse,
    responses={
        200: {
            "description": "Successful authentication",
            "content": {
                "application/json": {
                    "example": {"access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...", "token_type": "bearer"}
                }
            },
        },
        401: {"description": "Invalid username or password"},
    },
)
async def create_token(
    username: str = Form(..., description="The username for authentication."),
    password: str = Form(..., description="The password for authentication."),
) -> TokenResponse:
    """Authenticate user and create JWT access token.

    Args:
        username: User's username
        password: User's password (verified against Argon2 hash)

    Returns:
        TokenResponse containing the JWT access token

    Raises:
        HTTPException 401: Invalid credentials
        HTTPException 400: Token creation disabled (public client mode)

    """
    is_create_token_endpoint_enabled()
    access_token = await create_access_token(username, password)
    return TokenResponse(access_token=access_token)


@router.get(
    "/me",
    tags=[TAG_AUTH],
    summary="GetCurrentUser",
    description=f"""\
{_EXT}

Returns information about the currently authenticated user.

This endpoint is useful for:
- Verifying that a token is valid
- Retrieving the username associated with the current session
- Testing authentication configuration

The username is extracted from the JWT token's `preferred_username` claim (if present)
or falls back to the `sub` (subject) claim.
""",
    response_model=MeResponse,
    responses={
        200: {
            "description": "Authenticated user information",
            "content": {"application/json": {"example": {"username": "user1"}}},
        },
        400: {"description": "Authentication is not enabled"},
        401: {"description": "Invalid or expired token"},
    },
)
async def get_me(
    token: str | None = auth_depends_factory(),
) -> MeResponse:
    """Get the current authenticated user's information.

    Args:
        token: JWT access token (injected via auth_depends_factory)

    Returns:
        MeResponse containing the username

    Raises:
        HTTPException 400: Authentication not enabled
        HTTPException 401: Invalid or missing token

    """
    if token is None:
        raise_bad_request("Authentication is not enabled.")
    payload = await decode_token(token)

    return MeResponse(username=extract_username(payload))
