# Configuration

## CLI Options

```text
sapporo --help
usage: sapporo [-h] [--host str] [--port int] [--debug] [--run-dir PATH]
               [--service-info PATH] [--executable-workflows PATH]
               [--run-sh PATH] [--url-prefix str] [--base-url str]
               [--allow-origin str] [--auth-config PATH]
               [--run-remove-older-than-days int]
               [--snapshot-interval int] [--cancel-grace-seconds int]

options:
  -h, --help                       show this help message and exit
  --host str                       Host address for the service
                                   (default: 127.0.0.1)
  --port int                       Port number for the service
                                   (default: 1122)
  --debug                          Enable debug mode (default: False)
  --run-dir PATH                   Directory where the runs are stored
                                   (default: ./runs)
  --service-info PATH              Path to the service_info.json file
  --executable-workflows PATH      Path to the executable_workflows.json file
  --run-sh PATH                    Path to the run.sh script
  --url-prefix str                 URL prefix for the service endpoints
                                   (default: /ga4gh/wes/v1)
  --base-url str                   Base URL for downloading the output files
                                   of the executed runs
                                   (default: http://{host}:{port}{url_prefix})
  --allow-origin str               Access-Control-Allow-Origin header value
                                   (default: *)
  --auth-config PATH               Path to the auth_config.json file
  --run-remove-older-than-days int Clean up run directories with a start time
                                   older than the specified number of days
                                   (must be >= 1)
  --snapshot-interval int          Interval in minutes for DB snapshot
                                   rebuilds and cleanup jobs (must be >= 1,
                                   default: 30)
  --cancel-grace-seconds int       Seconds between SIGTERM and SIGKILL when
                                   a run is canceled (must be >= 0,
                                   default: 30)
```

## Environment Variables

All CLI options can be set via environment variables with the `SAPPORO_` prefix:

| CLI Option | Environment Variable | Default |
|---|---|---|
| `--host` | `SAPPORO_HOST` | `127.0.0.1` (`0.0.0.0` inside Docker) |
| `--port` | `SAPPORO_PORT` | `1122` |
| `--debug` | `SAPPORO_DEBUG` | `False` |
| `--run-dir` | `SAPPORO_RUN_DIR` | `./runs` |
| `--service-info` | `SAPPORO_SERVICE_INFO` | Built-in default |
| `--executable-workflows` | `SAPPORO_EXECUTABLE_WORKFLOWS` | Built-in default |
| `--run-sh` | `SAPPORO_RUN_SH` | Built-in default |
| `--url-prefix` | `SAPPORO_URL_PREFIX` | `/ga4gh/wes/v1` |
| `--base-url` | `SAPPORO_BASE_URL` | `http://{host}:{port}{url_prefix}` |
| `--allow-origin` | `SAPPORO_ALLOW_ORIGIN` | `*` |
| `--auth-config` | `SAPPORO_AUTH_CONFIG` | Built-in default |
| `--run-remove-older-than-days` | `SAPPORO_RUN_REMOVE_OLDER_THAN_DAYS` | None |
| `--snapshot-interval` | `SAPPORO_SNAPSHOT_INTERVAL` | `30` |
| `--cancel-grace-seconds` | `SAPPORO_CANCEL_GRACE_SECONDS` | `30` |
| - | `SAPPORO_EXTRA_DOCKER_ARGS` | (unset) |

`SAPPORO_EXTRA_DOCKER_ARGS` holds additional `docker run` flags for the workflow engine containers, separated by spaces. The bundled `run.sh` reads it in `set_extra_docker_args()` and passes the flags to the engine container of every run, for every engine. Use it to mount host directories that workflows read, or to limit the resources of the engine container.

```bash
# Example: mount a single directory
SAPPORO_EXTRA_DOCKER_ARGS="-v /data:/data"

# Example: mount multiple directories
SAPPORO_EXTRA_DOCKER_ARGS="-v /data:/data -v /ref:/ref"

# Example: limit the memory, the CPUs and the number of processes of the engine container
SAPPORO_EXTRA_DOCKER_ARGS="--memory 8g --cpus 4 --pids-limit 1024"
```

The flags apply to the engine container only. Containers that the engine starts for workflow steps through the Docker socket do not get them, so limit those through the configuration of the engine. To choose the flags for each run, for example to mount only the data that one workflow may read, edit `set_extra_docker_args()` in a [custom run.sh](#custom-runsh). The function can decide by `${wf_engine}`, `${wf_url}` and the owner of the run in `${run_dir}/username.txt`.

`--cancel-grace-seconds` is passed to `run.sh` as `SAPPORO_CANCEL_GRACE_SECONDS`. When a run is canceled or `run.sh` is shut down, the engine container is stopped with `docker stop` and the process group of the engine receives `SIGTERM`. The engine has this many seconds to stop the containers it started for workflow steps and to exit before it receives `SIGKILL`. See [Architecture - Cancellation](architecture.md#cancellation).

Priority: CLI arguments > Environment variables > Default values.

## URL Prefix

`--url-prefix` is the path under which sapporo serves the API. The default is `/ga4gh/wes/v1`, the default path of the WES specification. sapporo answers a request with the prefix and the same request without the prefix: with the default, `/ga4gh/wes/v1/service-info` and `/service-info` return the same response.

The prefix is part of the default `--base-url`, so the download URLs of the output files, the URLs of the logs in `run_log` and the server URL in the OpenAPI document include it. The Swagger UI at `/docs` also loads the OpenAPI document from a URL under the prefix.

If a reverse proxy serves sapporo under another path, set `--url-prefix` to that path. This works whether the proxy removes the path before it forwards a request or keeps it. Also set `--base-url` to the URL that clients use, so that clients can reach the download URLs. To serve the API without a prefix only, set `--url-prefix` to an empty string.

## service_info.json

Customize the response of `GET /service-info` by providing a JSON file via `--service-info`. The default is bundled at `sapporo/service_info.json`.

sapporo merges the file with built-in defaults: a field in the file replaces the default, and a field that the file does not have keeps the built-in value. You only need to write the fields that you want to change.

Two fields have a format of their own:

- `default_workflow_engine_parameters` is an object in the file. Each key is an engine name, and each value is the array of parameters that sapporo passes to that engine if a request has no `workflow_engine_parameters`. `GET /service-info` returns these parameters as one array, and each item has the engine name in `workflow_engine`.
- `default_workflow_engines` is an object. Each key is a workflow type, and each value is the engine that runs a `POST /runs` request without `workflow_engine`. Each key must be a type of `workflow_type_versions`, and each value must be an engine of `workflow_engine_versions`. Otherwise sapporo does not start. If a type has no entry, a request of that type must name its engine.

```json
{
  "default_workflow_engines": { "CWL": "cwltool", "WDL": "cromwell" },
  "default_workflow_engine_parameters": {
    "snakemake": [{ "name": "--cores", "type": "int", "default_value": "1" }]
  }
}
```

`workflow_type_versions` and `workflow_engine_versions` list the versions that `POST /runs` accepts (see [WES Compatibility - Engine and Versions of `POST /runs`](wes-compatibility.md#engine-and-versions-of-post-runs)). Write one or more versions for each workflow type, because `workflow_type_version` is a required field: if the list of a type is empty, `POST /runs` returns 400 for every request of that type. If a workflow language has no version of its own, write one value that the clients send, as the default file does with `1.0` for `SMK`.

`POST /runs` rejects `workflow_engine_parameters` that contain `;`, `|`, `&`, `$`, `` ` ``, `(`, `)`, `{`, `}`, `!`, a newline, a carriage return or a NUL character. The `name` and `default_value` of `default_workflow_engine_parameters` must not contain these characters either, because `run.sh` receives the defaults in the same way. If a default contains one of them, sapporo does not start.

## executable_workflows.json

Restrict which workflows can be executed using `--executable-workflows` or `SAPPORO_EXECUTABLE_WORKFLOWS`.

Format:

```json
{
  "workflows": [
    "https://example.com/workflow.cwl"
  ]
}
```

- An empty array allows all workflows. `workflow_engine_parameters` in `POST /runs` are then passed to the engine as given, apart from the characters listed in [service_info.json](#service_infojson). The submitter therefore also chooses the engine options, including options that weaken the isolation of the run, such as `--no-container` of cwltool. To restrict them, list the workflows.
- Each URL must be a remote resource (http/https).
- Any `workflow_url` in `POST /runs` must match this list or the request returns a 400 Bad Request error.
- While the list is not empty, `workflow_engine_parameters` in `POST /runs` is rejected with 400 Bad Request. Every run uses the `default_workflow_engine_parameters` of `service_info.json`, so a registered workflow runs only with the parameters that the administrator chose. Engine parameters could otherwise point the engine at another workflow or configuration file.
- `workflow_attachment` and `workflow_attachment_obj` stay available for input files. Whether a registered workflow reads a file from the attachments is decided by the workflow itself, so register only workflows that you trust.
- Query available workflows via `GET /executable-workflows`.

## Custom run.sh

Override the default `run.sh` script using `--run-sh` or `SAPPORO_RUN_SH`. This allows you to customize how workflow engines are invoked, add environment-specific upload or cleanup logic, or integrate new engines without modifying the bundled script. See [Architecture - run.sh](architecture.md#runsh-workflow-engine-abstraction) for details on the script structure.

## Supported Engine / Workflow Type Combinations

The sapporo API validates engines and workflow types independently, but only
certain combinations actually work at runtime. The default `run.sh` supports
the following:

| Engine | Workflow Type | Container Image | Notes |
|---|---|---|---|
| cwltool | CWL | `quay.io/commonwl/cwltool:3.3.20260925135507` | |
| toil | CWL | `quay.io/ucsc_cgl/toil:9.5.0` | A cancel does not stop the containers that toil started for workflow steps |
| ep3 | CWL | `ghcr.io/tom-tan/ep3:v1.7.0` | A cancel does not stop the containers that ep3 started for workflow steps |
| cromwell | WDL | `ghcr.io/sapporo-wes/cromwell-with-docker:92` | CWL support was removed in Cromwell 85 |
| nextflow | NFL | `nextflow/nextflow:26.10.0` | |
| snakemake | SMK | `snakemake/snakemake:v9.27.0` | |
| streamflow | CWL | `alphaunito/streamflow:0.2.0rc3` | Pre-release; uses cwl-runner interface. A cancel does not stop the containers that StreamFlow started for workflow steps |

## Output File Download

- List output files: `GET /runs/{run_id}/outputs`
- Download all outputs as zip: `GET /runs/{run_id}/outputs?download=true`
- Download a specific file: `GET /runs/{run_id}/outputs/{path}`
- Configure the base URL for downloads using `--base-url` or `SAPPORO_BASE_URL`. Files are accessible at `{base_url}/runs/{run_id}/outputs/{path}`.
- File names are used as the engine wrote them, so every output can be addressed. `location` in the outputs list percent-encodes the path.
- A symlink in `outputs/` is served when its target is inside the run directory (for example a Nextflow `publishDir` in `symlink` mode, which points into the work directory under `exe/`). A symlink to a directory is followed by the same rule, so the files inside it appear in the outputs list, in the ZIP download and in the RO-Crate. A symlink whose target is outside the run directory is rejected with 400 and left out of the ZIP download and the RO-Crate.

## Run Cleanup

Automatically remove old run directories using `--run-remove-older-than-days` or `SAPPORO_RUN_REMOVE_OLDER_THAN_DAYS`. The service periodically cleans up runs with a start time older than the specified number of days. The value must be an integer greater than or equal to 1; specifying `0` raises a `ValueError`.

## Logging

### Output

All log messages are written to **stderr**. Standard output is not used for logging.

### Format

```text
2025-01-01 12:00:00 INFO     sapporo.run - Starting workflow run
```

Format string: `%(asctime)s %(levelprefix)s %(name)s - %(message)s`

### Log Level

Controlled by the `--debug` flag (or `SAPPORO_DEBUG`):

| Flag | Root level | SQLAlchemy level |
|---|---|---|
| Off (default) | INFO | WARNING |
| `--debug` | DEBUG | INFO |
