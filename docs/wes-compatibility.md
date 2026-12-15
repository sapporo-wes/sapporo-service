# WES Compatibility

This document compares sapporo-wes 2.2.0 with [GA4GH WES 1.1.0](https://ga4gh.github.io/workflow-execution-service-schemas/). WES is the Workflow Execution Service API of the Global Alliance for Genomics and Health (GA4GH). sapporo-wes is the API specification that sapporo-service implements.

Every response of a WES endpoint validates against the WES 1.1.0 schema. sapporo adds endpoints, query parameters and fields to WES, and it requires some request fields that WES leaves optional.

## OpenAPI Specifications

| Spec | YAML | SwaggerUI |
|---|---|---|
| WES 1.1.0 | [`workflow_execution_service.openapi.yaml`](https://github.com/ga4gh/workflow-execution-service-schemas/blob/1.1.0/openapi/workflow_execution_service.openapi.yaml) | [View](https://petstore.swagger.io/?url=https://raw.githubusercontent.com/ga4gh/workflow-execution-service-schemas/1.1.0/openapi/workflow_execution_service.openapi.yaml) |
| sapporo-wes 2.0.0 | [`openapi/sapporo-wes-spec-2.0.0.yml`](https://github.com/sapporo-wes/sapporo-service/blob/main/openapi/sapporo-wes-spec-2.0.0.yml) | [View](https://petstore.swagger.io/?url=https://raw.githubusercontent.com/sapporo-wes/sapporo-service/main/openapi/sapporo-wes-spec-2.0.0.yml) |
| sapporo-wes 2.1.0 | [`openapi/sapporo-wes-spec-2.1.0.yml`](https://github.com/sapporo-wes/sapporo-service/blob/main/openapi/sapporo-wes-spec-2.1.0.yml) | [View](https://petstore.swagger.io/?url=https://raw.githubusercontent.com/sapporo-wes/sapporo-service/main/openapi/sapporo-wes-spec-2.1.0.yml) |
| sapporo-wes 2.2.0 | [`openapi/sapporo-wes-spec-2.2.0.yml`](https://github.com/sapporo-wes/sapporo-service/blob/main/openapi/sapporo-wes-spec-2.2.0.yml) | [View](https://petstore.swagger.io/?url=https://raw.githubusercontent.com/sapporo-wes/sapporo-service/main/openapi/sapporo-wes-spec-2.2.0.yml) |

When the service is running, open `http://localhost:1122/docs` to read the API of that instance.

## How sapporo Implements WES 1.1.0

WES leaves some parts open. This section describes what sapporo returns in those parts.

### `RunLog.outputs`

WES defines `outputs` as an object and does not define its content. sapporo returns one entry for each file under `outputs/` of the run directory. The key is the path of the file relative to `outputs/`. The value uses the field names of a CWL File object:

```json
{
  "outputs": {
    "qc/report.html": {
      "class": "File",
      "location": "http://localhost:1122/ga4gh/wes/v1/runs/29109b85-7935-4e13-8773-9def402c7775/outputs/qc/report.html",
      "basename": "report.html"
    }
  }
}
```

`location` is the URL of `GET /runs/{run_id}/outputs/{path}` for that file, so a client can download the file from it. `GET /runs/{run_id}/outputs` returns the same object.

### `Log.stdout` and `Log.stderr`

WES defines `stdout` and `stderr` of `run_log` as URLs, and does not define the endpoints behind them. sapporo returns the URLs of two sapporo endpoints:

```json
{
  "run_log": {
    "stdout": "http://localhost:1122/ga4gh/wes/v1/runs/29109b85-7935-4e13-8773-9def402c7775/logs/stdout",
    "stderr": "http://localhost:1122/ga4gh/wes/v1/runs/29109b85-7935-4e13-8773-9def402c7775/logs/stderr"
  }
}
```

`GET /runs/{run_id}/logs/stdout` and `GET /runs/{run_id}/logs/stderr` return the content of `stdout.log` and `stderr.log` of the run directory as `text/plain`. For a running run, the response is the log up to the time of the request. The endpoints accept the same token as `GET /runs/{run_id}`. If the run directory has no log file, `run_log` has no key for that log, and the endpoint returns 404.

### `ServiceInfo.default_workflow_engine_parameters`

WES defines a flat array of parameters and does not say which engine a parameter belongs to. One sapporo instance serves several engines, so sapporo adds `workflow_engine` to each item:

```json
{
  "default_workflow_engine_parameters": [
    { "name": "--cores", "type": "int", "default_value": "1", "workflow_engine": "snakemake" }
  ]
}
```

### Task Endpoints

sapporo does not record a log for each task of a workflow. For an existing run, `GET /runs/{run_id}/tasks` returns 200 with an empty list:

```json
{ "task_logs": [], "next_page_token": "" }
```

`GET /runs/{run_id}/tasks/{task_id}` returns 404, because no task ID exists. `RunLog` has no `task_logs_url` and no `task_logs`.

### Fields Without a Value

If an optional field has no value, sapporo leaves the key out of the response. sapporo does not send `null`. For example, `GET /runs/{run_id}` of a running run has no `end_time`, no `exit_code` and no `outputs`.

`next_page_token` of `GET /runs` is an empty string on the last page.

### Engine and Versions of `POST /runs`

`workflow_engine` is optional, as in WES. If a request has no `workflow_engine`, sapporo uses the engine that `default_workflow_engines` of `GET /service-info` gives for the workflow type. If the service has no default engine for that type, `POST /runs` returns 400. If a request has `workflow_engine_version` but no `workflow_engine`, `POST /runs` also returns 400, because WES requires `workflow_engine` in that case.

WES requires that `workflow_type_version` and `workflow_engine_version` are versions that the service supports. sapporo compares both values with the lists of `GET /service-info`. If `workflow_type_version` is not in `workflow_type_versions` of the workflow type, `POST /runs` returns 400. If a request has `workflow_engine_version` and the value is not in `workflow_engine_versions` of the workflow engine, `POST /runs` also returns 400. sapporo compares the versions as strings, and only an exact match is valid. For example, with the default lists, `v1.2` is a valid `workflow_type_version` of CWL, and `1.2` is not.

### Service Type and URL Path

`GET /service-info` reports `type` as `{"group": "org.ga4gh", "artifact": "wes", "version": "1.1.0"}` and `supported_wes_versions` as `["1.1.0", "sapporo-wes-2.2.0"]`. You can replace both values in `service_info.json`.

By default, sapporo serves the API under `/ga4gh/wes/v1`, which is the default path of the WES specification. sapporo also answers the same requests without the prefix. See [Configuration - URL Prefix](configuration.md#url-prefix).

### Unknown Run ID

A run ID that does not exist returns 404 on every endpoint. This includes an ID that is not a UUID.

## Differences from WES 1.1.0

### Stricter Requests

| Item | WES 1.1.0 | sapporo-wes 2.2.0 | Reason |
|---|---|---|---|
| `POST /runs` form fields `workflow_type`, `workflow_type_version`, `workflow_url` | Optional in the form schema, required in `RunRequest` | Required | sapporo cannot run a workflow without them |
| `POST /runs` `requestBody` | `required: false` | `required: true` | A request without a body cannot start a run |
| `ErrorResponse` fields `msg`, `status_code` | Optional | Required | Every error response has both fields |
| `auth_instructions_url` | `string` | `string` (`format: uri`) | sapporo validates the value as a URL |

### Additions

| Item | Addition | Reason |
|---|---|---|
| `State` | `DELETING`, `DELETED` | `DELETE /runs/{run_id}` deletes the files of a run and keeps the run in the list |
| `workflow_params` | A string, in addition to an object | A client can send parameters that are not JSON, for example YAML text. `request.workflow_params` of `GET /runs/{run_id}` is then that string |
| `POST /runs` | `workflow_attachment_obj`: a JSON array of `{"file_name": ..., "file_url": ...}` | sapporo downloads the files into the execution directory. `file_url` must use `http` or `https` |
| `POST /runs` | An `application/json` request body, in addition to `multipart/form-data` | A request without a file upload does not need a form |
| `GET /runs` | Query parameters `sort_order`, `state`, `run_ids`, `tags`, `latest` | Filtering and sorting |
| `RunListResponse` | `total_runs` | The number of runs that match the query |
| `DefaultWorkflowEngineParameter` | `workflow_engine` | See [`ServiceInfo.default_workflow_engine_parameters`](#serviceinfodefault_workflow_engine_parameters) |
| `ServiceInfo` | `default_workflow_engines` | The engine that runs a request without `workflow_engine`, for each workflow type |

Query parameters of `GET /runs`. sapporo combines all filters with AND:

| Parameter | Type | Default | Description |
|---|---|---|---|
| `sort_order` | `"asc" \| "desc"` | `"desc"` | Sort by `start_time` |
| `state` | `State` | - | Return only the runs in this state |
| `run_ids` | List of strings (repeat the parameter) | - | Return only these runs |
| `tags` | List of `key:value` strings (repeat the parameter) | - | Return only the runs that have all of these tags |
| `latest` | `bool` | `false` | Read each listed run from its run directory instead of the run index |

### Behavior

| Item | Behavior |
|---|---|
| `GET /runs` | The response comes from the run index, and the index can be behind the run directory (see [Architecture - SQLite Index](architecture.md#sqlite-index)). To read the current state of a run, use `GET /runs/{run_id}` or `GET /runs/{run_id}/status`, or pass `latest=true` |
| `system_state_counts` | sapporo counts the runs in the run index. If the request has a valid token, sapporo counts only the runs of that user |

### sapporo-only Endpoints

| Endpoint | Method | Description |
|---|---|---|
| `/runs/{run_id}` | `DELETE` | Delete a run and its files |
| `/runs` | `DELETE` | Delete the runs in `run_ids`. A request without `run_ids` returns 400 |
| `/executable-workflows` | `GET` | List the workflows that the service can execute |
| `/runs/{run_id}/outputs` | `GET` | List the output files. With `download=true`, download them as a ZIP file. `name` sets the name of the ZIP file and of its root directory |
| `/runs/{run_id}/outputs/{path}` | `GET` | Download one output file |
| `/runs/{run_id}/logs/stdout`, `/runs/{run_id}/logs/stderr` | `GET` | Download the standard output or the standard error of the workflow engine as plain text |
| `/runs/{run_id}/ro-crate` | `GET` | Download the RO-Crate metadata. With `download=true`, download the whole crate as a ZIP file |
| `/token` | `POST` | Authenticate and get a JSON Web Token (JWT) |
| `/me` | `GET` | Return the user of the token |

## Changes Between sapporo-wes Versions

### 2.1.0 to 2.2.0

sapporo-service 2.5.0 implements sapporo-wes 2.2.0. These changes align the responses with the WES 1.1.0 schema.

| Item | sapporo-wes 2.1.0 | sapporo-wes 2.2.0 |
|---|---|---|
| `RunLog.outputs` and `outputs` of `GET /runs/{run_id}/outputs` | Array of `{"file_name": ..., "file_url": ...}` | Object. The key is the file path, and the value has `class`, `location` and `basename` |
| `ServiceInfo.default_workflow_engine_parameters` | Object with one array for each engine name | Array. Each item has `workflow_engine` |
| `run_log.stdout`, `run_log.stderr` | The content of the logs | The URLs of `GET /runs/{run_id}/logs/stdout` and `GET /runs/{run_id}/logs/stderr` |
| Optional field without a value | `null` | The key is absent |
| `next_page_token` on the last page | `null` | `""` |
| `GET /runs/{run_id}/tasks` | 400 | 200 with an empty `task_logs` |
| `GET /runs/{run_id}/tasks/{task_id}` | 400 | 404 |
| Run ID that is not a UUID | 400 | 404 |
| `POST /runs` `workflow_engine` | Required | Optional |
| `GET /runs` `latest` | Default `true` | Default `false` |
| `start_time`, `end_time` | The value of the run directory, which can have no UTC offset | Always with a UTC offset, for example `2024-01-15T10:30:00Z` |
| `ServiceInfo.type` (default) | `{"group": "sapporo-wes", "artifact": "wes", "version": "sapporo-wes-2.1.0"}` | `{"group": "org.ga4gh", "artifact": "wes", "version": "1.1.0"}` |
| `ServiceInfo.supported_wes_versions` (default) | `["sapporo-wes-2.1.0"]` | `["1.1.0", "sapporo-wes-2.2.0"]` |
| URL prefix (default) | None | `/ga4gh/wes/v1`. Requests without the prefix still work |

### 2.0.0 to 2.1.0

| Item | sapporo-wes 2.0.0 | sapporo-wes 2.1.0 |
|---|---|---|
| `POST /runs` `workflow_type_version` | Optional. sapporo selected a version from service-info | Required |
| `POST /runs` `workflow_url` | Optional | Required. For an uploaded workflow, use the relative path of the attachment |
| `RunListResponse.total_runs` | Absent | Added |
| `POST /runs` request body | `multipart/form-data` | `multipart/form-data` or `application/json` |
| `GET /runs` `tags` | Absent | Added |
| `DELETE /runs` | Absent | Added |
| `GET /runs/{run_id}/outputs` `name` | Absent | Added |
