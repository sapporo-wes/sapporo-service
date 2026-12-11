"""Integration tests for cwltool workflow engine."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from tests.integration.conftest import (
    RESOURCES_DIR,
    get_run_log,
    submit_workflow,
    wait_for_completion,
)

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

CWL_DIR = RESOURCES_DIR / "cwl"


class TestCwltoolHelloWorkflow:
    def test_hello_completes(self, sapporo_client: httpx.Client) -> None:
        """Submit CWL hello workflow -> poll -> assert COMPLETE."""
        run_id = submit_workflow(
            sapporo_client,
            wf_type="CWL",
            wf_type_version="v1.2",
            wf_engine="cwltool",
            wf_url="hello.cwl",
            params_file=CWL_DIR / "hello_params.json",
            attachments=[
                CWL_DIR / "hello.cwl",
                CWL_DIR / "input.txt",
            ],
        )

        state = wait_for_completion(sapporo_client, run_id)
        assert state == "COMPLETE"

        log = get_run_log(sapporo_client, run_id)
        assert log["run_log"]["exit_code"] == 0
        assert log["outputs"] is not None
        assert len(log["outputs"]) > 0

    def test_run_log_urls_return_the_logs_of_a_complete_run(self, sapporo_client: httpx.Client) -> None:
        """run_log.stdout and run_log.stderr are URLs, and each URL returns the log as plain text."""
        run_id = submit_workflow(
            sapporo_client,
            wf_type="CWL",
            wf_type_version="v1.2",
            wf_engine="cwltool",
            wf_url="hello.cwl",
            params_file=CWL_DIR / "hello_params.json",
            attachments=[
                CWL_DIR / "hello.cwl",
                CWL_DIR / "input.txt",
            ],
        )
        assert wait_for_completion(sapporo_client, run_id) == "COMPLETE"

        run_log = get_run_log(sapporo_client, run_id)["run_log"]
        logs = {}
        for name in ("stdout", "stderr"):
            path = urlsplit(run_log[name]).path
            assert path.endswith(f"/runs/{run_id}/logs/{name}")
            res = sapporo_client.get(path)
            assert res.status_code == 200
            assert res.headers["content-type"] == "text/plain; charset=utf-8"
            assert res.headers["content-length"] == str(len(res.content))
            logs[name] = res.text

        assert "Final process status is success" in logs["stderr"]
        assert logs["stdout"] != logs["stderr"]

    def test_run_log_stderr_url_returns_the_error_of_a_failed_run(self, sapporo_client: httpx.Client) -> None:
        run_id = submit_workflow(
            sapporo_client,
            wf_type="CWL",
            wf_type_version="v1.2",
            wf_engine="cwltool",
            wf_url="fail.cwl",
            params_file=CWL_DIR / "sleep_params.json",
            attachments=[CWL_DIR / "fail.cwl"],
        )
        assert wait_for_completion(sapporo_client, run_id) == "EXECUTOR_ERROR"

        run_log = get_run_log(sapporo_client, run_id)["run_log"]
        res = sapporo_client.get(urlsplit(run_log["stderr"]).path)

        assert res.status_code == 200
        assert "permanentFail" in res.text


class TestCwltoolTrimmingAndQcWorkflow:
    """Trimmomatic + FastQC CWL workflow tests (Docker image pull required)."""

    def test_trimming_and_qc_completes(self, sapporo_client: httpx.Client) -> None:
        """Submit trimming_and_qc workflow with local sub-workflows."""
        run_id = submit_workflow(
            sapporo_client,
            wf_type="CWL",
            wf_type_version="v1.2",
            wf_engine="cwltool",
            wf_url="trimming_and_qc.cwl",
            params_file=CWL_DIR / "trimming_and_qc_params.json",
            attachments=[
                CWL_DIR / "trimming_and_qc.cwl",
                CWL_DIR / "fastqc.cwl",
                CWL_DIR / "trimmomatic_pe.cwl",
                CWL_DIR / "ERR034597_1.small.fq.gz",
                CWL_DIR / "ERR034597_2.small.fq.gz",
            ],
        )

        state = wait_for_completion(sapporo_client, run_id, timeout=600)
        assert state == "COMPLETE"

        log = get_run_log(sapporo_client, run_id)
        assert log["run_log"]["exit_code"] == 0
        assert log["outputs"] is not None
        assert len(log["outputs"]) >= 6

    def test_trimming_and_qc_packed_completes(self, sapporo_client: httpx.Client) -> None:
        """Submit packed CWL version (single file, no sub-workflow files)."""
        run_id = submit_workflow(
            sapporo_client,
            wf_type="CWL",
            wf_type_version="v1.2",
            wf_engine="cwltool",
            wf_url="trimming_and_qc_packed.cwl",
            params_file=CWL_DIR / "trimming_and_qc_params.json",
            attachments=[
                CWL_DIR / "trimming_and_qc_packed.cwl",
                CWL_DIR / "ERR034597_1.small.fq.gz",
                CWL_DIR / "ERR034597_2.small.fq.gz",
            ],
        )

        state = wait_for_completion(sapporo_client, run_id, timeout=600)
        assert state == "COMPLETE"

        log = get_run_log(sapporo_client, run_id)
        assert log["run_log"]["exit_code"] == 0
        assert log["outputs"] is not None
        assert len(log["outputs"]) >= 6

    def test_trimming_and_qc_remote_completes(self, sapporo_client: httpx.Client) -> None:
        """Submit remote CWL that references sub-workflows via GitHub URLs."""
        run_id = submit_workflow(
            sapporo_client,
            wf_type="CWL",
            wf_type_version="v1.2",
            wf_engine="cwltool",
            wf_url="trimming_and_qc_remote.cwl",
            params_file=CWL_DIR / "trimming_and_qc_params.json",
            attachments=[
                CWL_DIR / "trimming_and_qc_remote.cwl",
                CWL_DIR / "ERR034597_1.small.fq.gz",
                CWL_DIR / "ERR034597_2.small.fq.gz",
            ],
        )

        state = wait_for_completion(sapporo_client, run_id, timeout=600)
        assert state == "COMPLETE"

        log = get_run_log(sapporo_client, run_id)
        assert log["run_log"]["exit_code"] == 0
        assert log["outputs"] is not None
        assert len(log["outputs"]) >= 6


class TestCwltoolErrorCases:
    def test_nonexistent_workflow_url(self, sapporo_client: httpx.Client) -> None:
        """Submit a run with nonexistent workflow_url -> EXECUTOR_ERROR."""
        run_id = submit_workflow(
            sapporo_client,
            wf_type="CWL",
            wf_type_version="v1.2",
            wf_engine="cwltool",
            wf_url="nonexistent.cwl",
            params_file=CWL_DIR / "hello_params.json",
            attachments=[CWL_DIR / "input.txt"],
        )

        state = wait_for_completion(sapporo_client, run_id)
        assert state == "EXECUTOR_ERROR"

        log = get_run_log(sapporo_client, run_id)
        assert log["run_log"]["exit_code"] != 0
