# RO-Crate

## Overview

[RO-Crate](https://www.researchobject.org/ro-crate/) is a community effort to establish a lightweight approach to packaging research data with their metadata. It is based on [Schema.org](https://schema.org/) annotations in JSON-LD.

After each workflow run completes (or fails at the executor level), sapporo-service automatically generates an `ro-crate-metadata.json` file in the run directory. This metadata captures the full provenance of the run: the workflow executed, input parameters, output files, timestamps, exit codes, and runtime environment, enabling reproducibility and comparison of workflow executions.

## Conformance

The generated RO-Crate metadata conforms to the following specifications:

| Specification | Version | Notes |
|---|---|---|
| RO-Crate | 1.1 | Requested explicitly from ro-crate-py (0.15 or later) |
| WRROC Process Run Crate | 0.5 | Prerequisite for Workflow Run Crate |
| WRROC Workflow Run Crate | 0.5 | sapporo treats engines as black boxes |
| Workflow RO-Crate | 1.0 | Standard ComputationalWorkflow representation |

Workflow RO-Crate requires the main workflow to be a file in the crate or a web resource. The crate therefore declares Workflow Run Crate and Workflow RO-Crate only if `workflow_url` is an `http` or `https` URL, or a file under `exe/`. For any other `workflow_url`, the crate declares only RO-Crate 1.1 and Process Run Crate 0.5. This is the case for a run that failed because the workflow file was not attached. It is also the case for a service with a custom `run.sh` that reads `workflow_url` as the name of a workflow.

Provenance Run Crate is out of scope because it requires per-step execution info (`HowToStep`, `ControlAction`, `OrganizeAction`), which sapporo does not have. Sapporo delegates execution to workflow engines as black boxes and does not track individual step-level provenance.

## Generation Conditions

RO-Crate generation is triggered from `run.sh` after the workflow engine finishes. The following table describes when metadata is generated:

| Run State | RO-Crate Generated | Reason |
|---|---|---|
| `COMPLETE` | Yes | Normal success path |
| `EXECUTOR_ERROR` | Yes (`FailedActionStatus`) | Outputs may be absent, but metadata is still valuable |
| `SYSTEM_ERROR` | No | Preconditions not satisfied |
| `CANCELED` | No | Preconditions not satisfied |

If RO-Crate generation itself fails, `run.sh` writes `{"@error": "RO-Crate generation failed. Check stderr.log for details."}` to `ro-crate-metadata.json` and appends the Python error traceback to `stderr.log`. The `@error` key in the response indicates a generation failure, distinguishing it from a valid RO-Crate (which contains `@graph`) or a run where RO-Crate was not generated (which returns `null` via the API).

## Graceful Degradation

sapporo-service accepts arbitrary workflow engines and workflow languages via the WES API. Unknown engines or languages are expected cases, not errors. The RO-Crate generation applies the following fallback rules to produce valid metadata without crashing. All fallbacks are normal operation and do not emit warning logs (to prevent log file bloat in production). The Docker-based steps (MultiQC, samtools, vcftools, tataki) are the exception: a command that fails or exceeds its 300 second timeout is logged as a warning, and the step is skipped.

| Condition | Fallback Behavior |
|---|---|
| Unknown workflow language (`ro-crate-py` `LANG_MAP` miss) | Generic `ComputerLanguage` entity with `name` = workflow type string. WDL is special-cased with `@id` = `https://openwdl.org` |
| Unknown workflow engine (`_ENGINE_URL_MAP` miss) | `SoftwareApplication` with fragment identifier (`#engine_name`). No `url` property |
| `workflow_url` is not an `http` or `https` URL, and not a file under `exe/` | The workflow is a contextual entity with `@id` `#<workflow_url>` (percent-encoded) and `@type` `[SoftwareSourceCode, ComputationalWorkflow]`. The root has no `mainEntity`. See [Conformance](#conformance) |
| File metadata I/O error (`stat`, read, hash) | Error suppressed; affected properties omitted from the entity |
| Non-numeric `exit_code` | `FailedActionStatus` set; `exitCode` property omitted |
| Output file disappeared after listing | File skipped; remaining outputs processed normally |
| Missing `run_request.json` | `TypeError` raised with a descriptive message (generation cannot proceed) |
| tataki Docker unavailable or fails | Warning logged; `encodingFormat` left unchanged |

## Entity Graph

```text
@context: [ro-crate/1.1, wfrun/context, sapporo]

Root Dataset (./)
  +-- conformsTo    -> [process/0.5, workflow/0.5, workflow-ro-crate/1.0]
  +-- mainEntity    -> ComputationalWorkflow
  +-- mentions      -> [CreateAction]
  +-- hasPart       -> [all data entities]
  +-- datePublished -> ISO 8601 datetime

ComputationalWorkflow
  +-- @type: [File, SoftwareSourceCode, ComputationalWorkflow]
  +-- programmingLanguage -> ComputerLanguage
  +-- input  -> [FormalParameter...]
  +-- output -> [FormalParameter...]

CreateAction (#run_id)
  +-- instrument      -> ComputationalWorkflow
  +-- object          -> [File (inputs), PropertyValue (params)]
  +-- result          -> [File (outputs)]
  +-- agent           -> Person (from username.txt)
  +-- executedBy      -> [SoftwareApplication (engine), SoftwareApplication (sapporo)]
  +-- startTime       -> ISO 8601 datetime
  +-- endTime         -> ISO 8601 datetime
  +-- actionStatus    -> CompletedActionStatus | FailedActionStatus
  +-- exitCode        -> int (sapporo context)
  +-- description     -> summary text (e.g., "Executed wf.cwl using cwltool")
  +-- error           -> stderr tail (failure only)
  +-- containerImage  -> ContainerImage
  +-- subjectOf       -> [stdout.log, stderr.log, cmd.txt, system_logs.json, workflow_engine_params.txt]
  +-- multiqcStats    -> File (MultiQC stats)
```

The graph above is the graph of a crate that declares Workflow Run Crate. In a crate that declares only Process Run Crate (see [Conformance](#conformance)), the root has `conformsTo -> process/0.5` and no `mainEntity`, and the `ComputationalWorkflow` has `@type: [SoftwareSourceCode, ComputationalWorkflow]`. `CreateAction.instrument` references the `ComputationalWorkflow` in both cases.

### Root Data Entity

The root dataset includes:

- `name` / `description`: Generated from the run ID.
- `datePublished`: ISO 8601 datetime of when the RO-Crate was generated.
- `license`: A textual note stating that licensing of individual files is determined by their respective owners. The RO-Crate Metadata Descriptor (`ro-crate-metadata.json`) is separately licensed under CC0 1.0.
- `publisher`: Sapporo WES Project organization (the entity that generated and serves this crate).

### Workflow Entity

The `ComputationalWorkflow` entity represents the executed workflow. It conforms to the [Bioschemas ComputationalWorkflow 1.0-RELEASE](https://bioschemas.org/profiles/ComputationalWorkflow/1.0-RELEASE) profile. Supported workflow languages are resolved via `ro-crate-py`:

| Type | Language |
|---|---|
| `CWL` | Common Workflow Language |
| `WDL` | Workflow Description Language |
| `NFL` | Nextflow |
| `SMK` | Snakemake |

Unknown workflow types fall back to a generic `ComputerLanguage` entity with `name` set to the type string. The MIME type (`encodingFormat`) falls back to `text/plain`. These fallbacks are normal operation and do not produce log output.

If the workflow is not a file or a URL, the entity is a contextual entity. Its `@id` is the local identifier `#<workflow_url>` (percent-encoded), which Process Run Crate allows for a tool that the web does not describe. Its `@type` has no `File`, and it has no `encodingFormat`, because the crate has no file to describe. The root has no `mainEntity`, because `mainEntity` of the root is a property of Workflow RO-Crate.

### CreateAction

The `CreateAction` entity records the execution provenance:

- **`instrument`**: References the `ComputationalWorkflow`.
- **`object`**: Input files (`workflow_attachment`) and parameters (`workflow_params.json` key-value pairs as `PropertyValue` entities).
- **`result`**: Output files from the `outputs/` directory.
- **`agent`**: A `Person` entity derived from `username.txt` (when authentication is enabled).
- **`executedBy`**: References to `SoftwareApplication` entities for the workflow engine and sapporo.
- **`actionStatus`**: `CompletedActionStatus` (exit code 0) or `FailedActionStatus` (non-zero).
- **`description`**: Summary text (e.g., "Executed wf.cwl using cwltool").
- **`error`**: Last 20 lines of `stderr.log` (failure only).
- **`containerImage`**: Docker image extracted from `cmd.txt` (e.g., `quay.io/commonwl/cwltool:3.1.x`).
- **`subjectOf`**: References to `stdout.log`, `stderr.log`, `cmd.txt`, `system_logs.json`, and `workflow_engine_params.txt`.

## Custom Properties (sapporo context)

Custom properties are defined under the `https://w3id.org/ro/terms/sapporo` context. These properties enable the [Tonkaz](https://github.com/sapporo-wes/tonkaz) workflow comparison tool to perform fine-grained file-level comparison between runs.

| Property | Domain | Description |
|---|---|---|
| `exitCode` | `CreateAction` | Process exit code |
| `executedBy` | `CreateAction` | References to SoftwareApplication entities (engine, sapporo) |
| `lineCount` | `File` | Number of lines in a text file |
| `text` | `File` | Embedded file content (files <= 10 KB) |
| `multiqcStats` | `CreateAction` | Reference to MultiQC general stats JSON |
| `FileStats` | (type) | Type for samtools/vcftools statistics |
| `stats` | `File` | Link from File to FileStats |

File checksums use `sha256` (defined in the wfrun context).

## Bioinformatics Extensions

sapporo automatically runs bioinformatics analysis tools on output files to embed domain-specific statistics in the RO-Crate metadata.

### MultiQC Statistics

[MultiQC](https://multiqc.info/) is run in a Docker container (`quay.io/biocontainers/multiqc:1.35--pyhdfd78af_2`) automatically on the entire run directory after workflow completion. If Docker is not available, MultiQC is skipped. If MultiQC finds supported tool outputs (e.g., FastQC, samtools), it generates a `multiqc_general_stats.json` file. This file is:

- Stored at `{run_dir}/multiqc_general_stats.json`.
- Added to the crate as a `File` entity with full content embedded.
- Referenced from the `CreateAction` via the `multiqcStats` property.

### samtools Stats (BAM/SAM)

For output files with BAM (`.bam`) or SAM (`.sam`) format (detected via EDAM ontology), `samtools flagstats` is run in a Docker container (`quay.io/biocontainers/samtools:1.24--h9dcdb79_1`). The resulting `FileStats` entity includes:

| Property | Description |
|---|---|
| `totalReads` | Total number of reads |
| `mappedReads` | Number of mapped reads |
| `unmappedReads` | Number of unmapped reads |
| `duplicateReads` | Number of duplicate reads |
| `mappedRate` | Mapped reads / total reads |
| `unmappedRate` | Unmapped reads / total reads |
| `duplicateRate` | Duplicate reads / total reads |

### vcftools Stats (VCF)

For output files with VCF format (`.vcf`, `.vcf.gz`), `vcf-stats` is run in a Docker container (`quay.io/biocontainers/vcftools:0.1.17--pl5321h077b44d_0`). The resulting `FileStats` entity includes:

| Property | Description |
|---|---|
| `variantCount` | Total number of variants |
| `snpsCount` | Number of SNPs |
| `indelsCount` | Number of indels |

### EDAM Format Auto-detection

Output files are automatically annotated with [EDAM ontology](http://edamontology.org/) format identifiers based on file extension. EDAM entities use `@type: "Thing"` as they represent ontology terms rather than web resources. The mapping is defined in `sapporo/ro_crate.py` (`EDAM_MAPPING` dict). Common non-bioinformatics formats (JSON, CSV, TSV, HTML, YAML, Markdown, ZIP, gzip, plain text) are also mapped to their IANA media types.

### tataki Content-Based Format Detection

[tataki](https://github.com/sapporo-wes/tataki) is run in a Docker container (`ghcr.io/sapporo-wes/tataki:v0.7.0`) against all output files after the extension-based EDAM detection. tataki detects file formats by inspecting file content (magic bytes, structure analysis) rather than relying on file extensions, covering both bioinformatics formats (BAM, VCF, FASTQ, ...) and common formats (TSV, CSV, JSON, HTML, PDF, PNG, SVG).

When tataki identifies a file's format, the file's `encodingFormat` is replaced with the EDAM ontology entity returned by tataki. Files that tataki cannot identify retain their original `encodingFormat` (extension-based EDAM + MIME type).

This enrichment enables [tonkaz](https://github.com/sapporo-wes/tonkaz) Level 1-3 file-content comparison on typical workflow outputs. If the `docker` command is not on PATH, the enrichment is skipped without a log entry; if tataki fails or times out, a warning is logged and the enrichment is skipped.

## API Endpoint

### `GET /runs/{run_id}/ro-crate`

Retrieve the RO-Crate metadata for a completed run.

| Parameter | Default | Response |
|---|---|---|
| `download=false` | JSON-LD | `application/ld+json` |
| `download=true` | ZIP archive | `application/zip` |

When `download=true`, the response is a ZIP archive of `ro-crate-metadata.json`, `README.md`, and the files and directories that the crate lists as data entities. Files of the run directory that the crate does not list, such as `run.pid`, `run_request.json` and `username.txt`, are not included. A file directly under the run directory is included only when it is a regular file. A file below `outputs/` or `exe/` is included when the file, or the target of its symlink, lies inside the run directory. Before the crate is generated, the ZIP is empty. When `download=false`, only the `ro-crate-metadata.json` content is returned as JSON-LD.

When [authentication](authentication.md) is enabled, this endpoint is protected and requires a valid JWT token.

## Implementation

RO-Crate generation is implemented in `sapporo/ro_crate.py` and called from `run.sh` after the workflow engine completes (or fails). It runs in the same subprocess as the workflow execution.

The entry point is `generate_ro_crate(run_dir)`, invoked from `run.sh` via the CLI as:

```bash
sapporo-cli generate-ro-crate ${run_dir}
```

The generation flow:

1. Create a base crate with the Process Run Crate profile and sapporo context.
2. Add the `ComputationalWorkflow` entity from the run request. If the workflow is a file or a URL, declare the Workflow Run Crate and Workflow RO-Crate profiles and set `mainEntity`.
3. Add `SoftwareApplication` entities for the workflow engine and sapporo.
4. Build the `CreateAction` with inputs, outputs, logs, and metadata.
5. Run MultiQC in Docker and attach statistics.
6. Run samtools/vcftools in Docker on applicable output files.
7. Run tataki in Docker to enrich output files with EDAM format IDs.

Steps 5 to 7 are skipped when the `docker` command is not on PATH. Each command has a 300 second timeout; a failure or timeout is logged as a warning and the step is skipped.
8. Write `ro-crate-metadata.json` and `README.md` to the run directory.

## Validation

You can validate a generated RO-Crate with [roc-validator](https://github.com/crs4/rocrate-validator). Pass the run directory and the Workflow Run Crate 0.5 profile:

```bash
uv run rocrate-validator validate --profile-identifier workflow-run-crate-0.5 <run_dir>
```

For a crate that declares only Process Run Crate (see [Conformance](#conformance)), use `process-run-crate-0.5`.

Always include the version in the profile identifier. Without a version, `workflow-run-crate` selects the newest Workflow Run Crate profile of the installed roc-validator. In roc-validator 0.14 or later, the newest profile is Workflow Run Crate 0.6, which requires RO-Crate 1.3, and the validation fails.

All REQUIRED checks of the profile should pass. The Workflow Run Crate 0.5 profile includes the checks of RO-Crate 1.1, Process Run Crate 0.5 and Workflow RO-Crate 1.0. RECOMMENDED checks may produce warnings for optional properties that sapporo does not populate (e.g., `author` on the Root Data Entity, `license` as a `CreativeWork` entity).

## Example

A complete RO-Crate example is available in [`tests/ro-crate/`](../tests/ro-crate/):

- `ro-crate-metadata.json`: Generated metadata (quick reference copy)
- `ro-crate_dir/`: Sample run directory with all source files and generated metadata

See [`tests/ro-crate/README.md`](../tests/ro-crate/README.md) for details.
