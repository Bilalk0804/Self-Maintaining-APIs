from __future__ import annotations

import json
import shutil
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from Driftwatch.Mapping.Model import SurfaceMap
from Driftwatch.Match.Resolver import Usage
from Driftwatch.Match.Scorer import Finding
from Driftwatch.Services.GithubPublisher import PublishedArtifact, PublishRequest
from Driftwatch.Services.JobQueue import JobClaim
from Driftwatch.Services.ScanResults import FindingDecision, StoredFinding
from Driftwatch.Services.ScanWorker import (
    CacheArtifactLoader,
    ScanArtifactError,
    ScanRepositoryWorker,
)
from Driftwatch.Watch.Differ import Delta
from Driftwatch.Worker import DurableJobWorker


class Queue:
    def __init__(self) -> None:
        self.succeeded: list[UUID] = []
        self.failed: list[tuple[UUID, str]] = []

    def succeed(self, job_id: UUID) -> None:
        self.succeeded.append(job_id)

    def fail(self, job_id: UUID, error: str, *, retry_after: object = None) -> None:
        self.failed.append((job_id, error))


class Artifacts:
    def __init__(self, deltas: list[Delta], surface_map: SurfaceMap) -> None:
        self.deltas = deltas
        self.surface_map = surface_map
        self.calls: list[str] = []

    def load(self, provider: str) -> tuple[list[Delta], SurfaceMap]:
        self.calls.append(provider)
        if provider != self.surface_map.provider:
            raise ScanArtifactError(f"wrong provider {provider}")
        return self.deltas, self.surface_map


class Store:
    def __init__(self) -> None:
        self.started: list[dict] = []
        self.finished: list[dict] = []
        self.findings: list[FindingDecision] = []
        self.publishes: list[tuple[UUID, PublishedArtifact]] = []
        self._scan_id = uuid4()

    def start_scan(self, **kwargs: object) -> UUID:
        self.started.append(kwargs)
        return self._scan_id

    def finish_scan(self, scan_id: UUID, **kwargs: object) -> None:
        self.finished.append({"scan_id": scan_id, **kwargs})

    def upsert_findings(
        self,
        scan_id: UUID,
        *,
        account_id: str,
        repository_id: str,
        decisions: list[FindingDecision],
    ) -> list[StoredFinding]:
        self.findings.extend(decisions)
        return [
            StoredFinding(
                id=uuid4(),
                fingerprint=item.finding.fingerprint,
                action=item.action,
                reason=item.reason,
                finding=item.finding,
            )
            for item in decisions
        ]

    def record_publish(
        self,
        finding_id: UUID,
        *,
        repository_id: str,
        change_fingerprint: str,
        github_repository: str,
        artifact: PublishedArtifact,
    ) -> None:
        self.publishes.append((finding_id, artifact))


class Publisher:
    def __init__(self) -> None:
        self.requests: list[PublishRequest] = []

    def publish(self, request: PublishRequest) -> PublishedArtifact:
        self.requests.append(request)
        return PublishedArtifact(
            kind=request.kind,
            repository=request.repository,
            number=11,
            url=f"https://github.com/{request.repository}/issues/11",
            created=True,
        )


def _surface_map() -> SurfaceMap:
    root = Path(__file__).resolve().parents[2]
    path = root / ".cache" / "surface_map.json"
    if not path.is_file():
        pytest.skip("stripe surface map fixture missing; run ./scripts/fetchFixtures.sh")
    return SurfaceMap.load(path)


def _sample_repo() -> Path:
    return Path(__file__).resolve().parents[1] / "fixtures" / "sampleRepo"


def _payload(workspace: Path, **extra: str) -> dict[str, str]:
    body = {
        "account_id": "account-1",
        "repository_id": "repo-1",
        "provider": "stripe",
        "repository_path": str(workspace),
        "commit_sha": "abc123",
        "trigger": "manual",
        "repo_mode": "issue_with_diff",
        "base_branch": "main",
    }
    body.update(extra)
    return body


def _claim(payload: dict, *, job_id: str = "00000000-0000-0000-0000-0000000000aa") -> JobClaim:
    return JobClaim(UUID(job_id), "scan_repository", payload, attempts=1)


def test_scan_worker_writes_findings_and_succeeds(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    shutil.copytree(_sample_repo(), workspace)
    smap = _surface_map()
    artifacts = Artifacts([], smap)
    queue = Queue()
    store = Store()
    worker = ScanRepositoryWorker(
        queue, artifacts, worker_id="scan-1", store=store
    )

    result = worker.process(_claim(_payload(workspace)))

    assert result.status in {"succeeded", "skipped_no_dependency"}
    assert result.findings_count == 0
    assert result.scan_id == str(store._scan_id)
    assert queue.succeeded
    assert not queue.failed
    assert store.started and store.finished
    out = Path(result.findings_path)
    assert out.is_file()
    body = json.loads(out.read_text(encoding="utf-8"))
    assert body["provider"] == "stripe"
    assert body["findings"] == []


def test_scan_worker_publishes_issues_when_configured(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    shutil.copytree(_sample_repo(), workspace)
    smap = _surface_map()
    finding = Finding(
        change_fingerprint="chgfp01",
        change_type="param_renamed",
        severity="breaking",
        surface_ref="api:stripe/op:post_v1_charges/param:source",
        usage=Usage(
            surface_ref="api:stripe/op:post_v1_charges/param:source",
            match_kind="param_keyword",
            file_path="app/Payments.py",
            start_line=1,
            end_line=1,
            start_byte=0,
            end_byte=10,
            symbol_ref="stripe.Charge.create",
            snippet="source=tok",
            resolution_confidence=1.0,
        ),
        confidence=0.8,
        renamed_to="payment_method",
        detail="renamed",
    )

    class FixedArtifacts(Artifacts):
        def load(self, provider: str) -> tuple[list[Delta], SurfaceMap]:
            self.calls.append(provider)
            return [], self.surface_map

    # Inject findings by patching scan_repo via a custom worker execute path:
    # use a tiny subclass that replaces scan results after load.
    queue = Queue()
    store = Store()
    publisher = Publisher()
    worker = ScanRepositoryWorker(
        queue,
        FixedArtifacts([], smap),
        worker_id="scan-1",
        store=store,
        publisher=publisher,
    )

    original_execute = worker._execute

    def execute_with_finding(claim: JobClaim):
        # Monkeypatch scan_repo inside the module for this call.
        import Driftwatch.Services.ScanWorker as module

        real_scan = module.scan_repo

        def fake_scan(repo_root, deltas, surface_map):
            result = real_scan(repo_root, deltas, surface_map)
            result.findings = [finding]
            result.skipped_reason = None
            return result

        module.scan_repo = fake_scan  # type: ignore[assignment]
        try:
            return original_execute(claim)
        finally:
            module.scan_repo = real_scan  # type: ignore[assignment]

    worker._execute = execute_with_finding  # type: ignore[method-assign]

    result = worker.process(
        _claim(
            _payload(
                workspace,
                github_repository="acme/payments",
                repo_mode="issue_with_diff",
            )
        )
    )

    assert result.findings_count == 1
    assert len(publisher.requests) == 1
    assert publisher.requests[0].kind == "issue"
    assert publisher.requests[0].repository == "acme/payments"
    assert store.publishes
    assert result.published[0].url.endswith("/issues/11")


def test_scan_worker_rejects_workspace_escape(tmp_path: Path) -> None:
    smap = _surface_map()
    queue = Queue()
    worker = ScanRepositoryWorker(
        queue,
        Artifacts([], smap),
        worker_id="scan-1",
        workspace_root=tmp_path / "allowed",
    )
    (tmp_path / "allowed").mkdir()

    with pytest.raises(ValueError, match="escapes workspace root"):
        worker.process(_claim(_payload(_sample_repo())))

    assert queue.failed
    assert not queue.succeeded


def test_scan_worker_rejects_missing_payload_fields() -> None:
    smap = _surface_map()
    queue = Queue()
    worker = ScanRepositoryWorker(queue, Artifacts([], smap), worker_id="scan-1")

    with pytest.raises(ValueError, match="missing fields"):
        worker.process(_claim({"provider": "stripe"}))

    assert queue.failed


def test_cache_loader_requires_stripe_fixtures(tmp_path: Path) -> None:
    loader = CacheArtifactLoader(tmp_path)
    with pytest.raises(ScanArtifactError, match="missing Stripe fixtures"):
        loader.load("stripe")


def test_cache_loader_rejects_unknown_provider(tmp_path: Path) -> None:
    loader = CacheArtifactLoader(tmp_path)
    with pytest.raises(ScanArtifactError, match="not configured"):
        loader.load("openai")


class ClaimQueue(Queue):
    def __init__(self, next_claim: JobClaim | None) -> None:
        super().__init__()
        self._next_claim = next_claim

    def claim(self, worker_id: str) -> JobClaim | None:
        assert worker_id == "worker-1"
        next_claim = self._next_claim
        self._next_claim = None
        return next_claim


class Indexer:
    def __init__(self) -> None:
        self.calls: list[JobClaim] = []

    def process(self, claim: JobClaim) -> None:
        self.calls.append(claim)


def test_durable_worker_routes_scan_jobs(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    shutil.copytree(_sample_repo(), workspace)
    smap = _surface_map()
    claim = _claim(_payload(workspace))
    queue = ClaimQueue(claim)
    scanner = ScanRepositoryWorker(queue, Artifacts([], smap), worker_id="worker-1")
    durable = DurableJobWorker(queue, Indexer(), scanner, worker_id="worker-1")

    assert durable.run_once() is True
    assert queue.succeeded
    assert (workspace / ".driftwatch" / f"scan-{claim.id}.json").is_file()


def test_durable_worker_fails_unknown_kind() -> None:
    claim = JobClaim(
        UUID("00000000-0000-0000-0000-0000000000bb"),
        "unknown_kind",
        {},
        attempts=1,
    )
    queue = ClaimQueue(claim)
    durable = DurableJobWorker(
        queue,
        Indexer(),
        ScanRepositoryWorker(queue, Artifacts([], _surface_map()), worker_id="worker-1"),
        worker_id="worker-1",
    )

    assert durable.run_once() is True
    assert queue.failed[0][1].startswith("unsupported job kind")
