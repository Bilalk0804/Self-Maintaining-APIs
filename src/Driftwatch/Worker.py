"""Executable process for durable queue jobs (source indexing + repository scans)."""

from __future__ import annotations

import os
import signal
import socket
from pathlib import Path
from threading import Event

import psycopg

from Driftwatch.Services.JobQueue import JobQueue
from Driftwatch.Services.ScanResults import ScanResultRepository
from Driftwatch.Services.ScanWorker import (
    CacheArtifactLoader,
    ScanRepositoryWorker,
    build_github_publisher,
)
from Driftwatch.Services.SourceIngestion import SourceIndexWorker, SourceSnapshotRepository
from Driftwatch.Services.WorkerRuntime import WorkerRuntime, WorkerRuntimeConfig
from Driftwatch.Watch.PayloadIndexers import (
    OpenApiPayloadIndexer,
    PythonSdkPayloadIndexer,
    RazorpaySdkPayloadIndexer,
)


class DurableJobWorker:
    """Claim one queue job and route it by kind to the matching consumer."""

    def __init__(
        self,
        queue: JobQueue,
        indexer: SourceIndexWorker,
        scanner: ScanRepositoryWorker,
        *,
        worker_id: str,
    ) -> None:
        self._queue = queue
        self._indexer = indexer
        self._scanner = scanner
        self._worker_id = worker_id

    def run_once(self) -> bool:
        """Process one queued job; return whether work was available."""
        claim = self._queue.claim(self._worker_id)
        if claim is None:
            return False
        if claim.kind == "index_source_snapshot":
            self._indexer.process(claim)
            return True
        if claim.kind == "scan_repository":
            try:
                self._scanner.process(claim)
            except (KeyError, TypeError, ValueError, OSError):
                # ScanRepositoryWorker already marked the job failed.
                return True
            return True
        self._queue.fail(claim.id, f"unsupported job kind: {claim.kind}")
        return True


def build_indexer(
    connection: psycopg.Connection[object],
    *,
    worker_id: str | None = None,
) -> SourceIndexWorker:
    """Build the source index worker with all currently supported indexers."""
    resolved_id = worker_id or _env("DRIFTWATCH_WORKER_ID", _default_worker_id())
    return SourceIndexWorker(
        JobQueue(connection),
        SourceSnapshotRepository(connection),
        {
            ("openai", "openapi"): OpenApiPayloadIndexer(),
            ("paypal", "openapi"): OpenApiPayloadIndexer("paypal"),
            ("paypal", "sdk_source"): PythonSdkPayloadIndexer("paypal"),
            ("stripe", "openapi"): OpenApiPayloadIndexer("stripe"),
            ("razorpay", "sdk_source"): RazorpaySdkPayloadIndexer(),
        },
        worker_id=resolved_id,
    )


def build_worker(
    connection: psycopg.Connection[object],
    *,
    worker_id: str | None = None,
) -> DurableJobWorker:
    """Build the durable worker that handles indexing and repository scans."""
    resolved_id = worker_id or _env("DRIFTWATCH_WORKER_ID", _default_worker_id())
    queue = JobQueue(connection)
    indexer = build_indexer(connection, worker_id=resolved_id)
    artifact_root = Path(
        _env("DRIFTWATCH_ARTIFACT_ROOT", str(Path.cwd() / ".cache"))
    ).expanduser()
    workspace_root_raw = os.getenv("DRIFTWATCH_WORKSPACE_ROOT")
    workspace_root = (
        Path(workspace_root_raw).expanduser()
        if workspace_root_raw and workspace_root_raw.strip()
        else None
    )
    # Publishing stays off until real-repo precision clears ~0.8.
    # Set DRIFTWATCH_ENABLE_PUBLISH=1 and DRIFTWATCH_GITHUB_TOKEN to opt in.
    publisher = None
    if _env("DRIFTWATCH_ENABLE_PUBLISH", "").lower() in {"1", "true", "yes"}:
        publisher = build_github_publisher(os.getenv("DRIFTWATCH_GITHUB_TOKEN"))
    scanner = ScanRepositoryWorker(
        queue,
        CacheArtifactLoader(artifact_root),
        worker_id=resolved_id,
        workspace_root=workspace_root,
        store=ScanResultRepository(connection),
        publisher=publisher,
    )
    return DurableJobWorker(queue, indexer, scanner, worker_id=resolved_id)


def main() -> None:
    """Run the durable worker until the process receives a termination signal."""
    connection = psycopg.connect(_required_env("DRIFTWATCH_DATABASE_URL"))
    stop_event = Event()
    _install_signal_handlers(stop_event)
    runtime = WorkerRuntime(
        build_worker(connection),
        worker_name=_env("DRIFTWATCH_WORKER_ID", _default_worker_id()),
        config=WorkerRuntimeConfig(
            idle_delay_seconds=_env_float("DRIFTWATCH_WORKER_IDLE_DELAY", 1.0),
            error_delay_seconds=_env_float("DRIFTWATCH_WORKER_ERROR_DELAY", 5.0),
        ),
    )
    try:
        runtime.run_forever(stop_event)
    finally:
        connection.close()


def _install_signal_handlers(stop_event: Event) -> None:
    def request_shutdown(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if not value or not value.strip():
        raise RuntimeError(f"{name} must be configured before starting the worker")
    return value


def _env(name: str, default: str) -> str:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        parsed = float(value)
    except ValueError as error:
        raise RuntimeError(f"{name} must be a number") from error
    if parsed < 0:
        raise RuntimeError(f"{name} must not be negative")
    return parsed


def _default_worker_id() -> str:
    return f"worker-{socket.gethostname()}-{os.getpid()}"


if __name__ == "__main__":
    main()
