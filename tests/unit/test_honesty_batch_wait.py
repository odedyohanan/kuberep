"""``BatchRunner.run`` wait loop: succeeded / incomplete / stall_ok / failed / timeout (K-ARCH-03, K-CODE-08).

No cluster. The real runner, Submitter and metric computation run; the seams are faked:
  - ``batch.now`` and ``batch.threading.Event.wait`` share a fake clock (wait advances it, never sleeps),
    so stall and timeout windows elapse instantly and deterministically;
  - the sampler thread is never started (only the final snapshot is sampled);
  - ``PodObserver`` is replaced by a scripted timeline of PodRecords as a function of the fake clock;
  - the dynamic client used by ``Submitter`` and the scheduling stack are small fakes.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from kuberep.config import Capability
from kuberep.observe.pods import PodRecord
from kuberep.results import ArtifactWriter
from kuberep.scenarios import batch
from kuberep.scenarios.base import RunContext
from kuberep.workloads.model import BatchWorkload, Job

T0 = 1000.0


class FakeClock:
    def __init__(self) -> None:
        self.t = T0

    def now(self) -> float:
        return self.t


def make_event_cls(clock: FakeClock) -> type:
    class FakeEvent:
        def __init__(self) -> None:
            self._set = False

        def set(self) -> None:
            self._set = True

        def is_set(self) -> bool:
            return self._set

        def wait(self, timeout: float | None = None) -> bool:
            if self._set:
                return True
            clock.t += timeout or 0.0
            return False

    return FakeEvent


class FakeThread:
    def __init__(self, target: Any = None, daemon: bool = False, **kw: Any) -> None:
        self.target = target

    def start(self) -> None:  # the 1 s sampler is not run; the final snapshot is still taken
        pass

    def join(self, timeout: float | None = None) -> None:
        pass


class SyncPool:
    def __init__(self, *a: Any, **kw: Any) -> None:
        pass

    def submit(self, fn, *args):
        fn(*args)

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        pass


@dataclass
class Life:
    """Scripted pod lifecycle, offsets in seconds after T0 (submission time)."""

    name: str
    job: str
    appear: float = 0.1
    bind: float | None = None
    finish: float | None = None
    final_phase: str = "Succeeded"
    disruption: str | None = None
    node: str = "kwok-0"

    def at(self, t: float) -> PodRecord | None:
        rel = t - T0
        if rel < self.appear:
            return None
        rec = PodRecord(name=self.name, job=self.job, seen_created=T0 + self.appear, phase="Pending")
        if self.bind is not None and rel >= self.bind:
            rec.seen_bound = rec.seen_running = T0 + self.bind
            rec.node, rec.phase, rec.bound_via = self.node, "Running", "watch"
        if self.finish is not None and rel >= self.finish:
            rec.seen_finished, rec.phase = T0 + self.finish, self.final_phase
            if self.disruption:
                rec.disruption_reason = self.disruption
        return rec


def make_observer_cls(clock: FakeClock, lives: list[Life], calls: list[str]) -> type:
    class FakeObserver:
        def __init__(self, kube: Any, namespace: str, selector: str) -> None:
            self.errors: list[str] = []
            self.relists = 0

        def start(self) -> FakeObserver:
            calls.append("observer.start")
            return self

        def stop(self) -> None:
            calls.append("observer.stop")

        def snapshot(self) -> list[PodRecord]:
            return [r for r in (lf.at(clock.t) for lf in lives) if r is not None]

    return FakeObserver


def make_dyn_cls(fail_jobs: set[str]) -> type:
    class FakeResource:
        namespaced = True

        def create(self, body: dict, namespace: str | None = None) -> None:
            if body["metadata"]["name"] in fail_jobs:
                raise RuntimeError("admission webhook denied the request")

    class FakeDyn:
        def __init__(self, api_client: Any) -> None:
            self.resources = SimpleNamespace(get=lambda api_version, kind: FakeResource())

    return FakeDyn


class FakeStack:
    NAME = "fake"
    LAYERS: dict[str, list[str]] = {}
    SEMANTICS = ["fake stack semantics"]

    def setup(self, kube, rctx, topology):
        return []

    def render(self, job, rctx):
        obj = {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": job.id, "namespace": rctx.namespace}}
        return SimpleNamespace(objects=[obj], semantic_notes=[])

    def job_times(self, kube, rctx):
        return {}


@pytest.fixture
def harness(tmp_path, monkeypatch):
    clock = FakeClock()
    calls: list[str] = []
    state = SimpleNamespace(clock=clock, calls=calls, lives=[], fail_jobs=set())
    monkeypatch.setattr(batch, "now", clock.now)
    monkeypatch.setattr(batch, "threading", SimpleNamespace(Event=make_event_cls(clock), Thread=FakeThread,
                                                            Lock=threading.Lock))
    monkeypatch.setattr(batch, "ThreadPoolExecutor", SyncPool)
    monkeypatch.setattr(batch, "PodObserver", make_observer_cls(clock, state.lives, calls))
    monkeypatch.setattr(batch, "node_inventory", lambda ctx: [])
    monkeypatch.setattr("kubernetes.dynamic.DynamicClient", make_dyn_cls(state.fail_jobs))

    def run(jobs: list[Job], *, timeout: float = 600, **params: Any):
        wl = BatchWorkload(name="t", generator="test", jobs=jobs, seed=1)
        path = tmp_path / "workload.json"
        path.write_text(json.dumps(wl.model_dump(mode="json")))
        ctx = RunContext(
            kube=SimpleNamespace(api_client=None), scenario=SimpleNamespace(metadata=SimpleNamespace(name="t")),
            params=params, seed=1, run_id="20260101-000000-t-abcdef", namespace="kuberep-workloads",
            timeout=timeout, capabilities={Capability.VIRTUAL_NODES}, topology=SimpleNamespace(pools=[]),
            artifacts=ArtifactWriter(tmp_path / "results", "run"), stack=FakeStack(),
            workload_source="file", workload_file=str(path),
        )
        out = batch.BatchRunner().run(ctx)
        return out, {m.name: m for m in out.metrics}, wl

    state.run = run
    return state


def job(id_: str, duration: float = 10, **kw: Any) -> Job:
    return Job(id=id_, arrival_s=0, duration_s=duration, **kw)


def test_all_jobs_completed_is_succeeded(harness):
    harness.lives += [Life("a-0", "a", bind=1, finish=11), Life("b-0", "b", bind=2, finish=12)]
    out, m, wl = harness.run([job("a"), job("b")], stall_s=5)
    assert out.status == "succeeded" and out.error is None
    assert m["jobs_completed"].value == 2
    assert harness.clock.t - T0 < 13  # stopped as soon as everything was done
    assert out.inputs["workload_checksum"] == wl.checksum()
    assert set(out.details["run_objects"]) >= {"a", "b", "a-0", "b-0"}
    assert harness.calls == ["observer.start", "observer.stop"]


def test_stall_without_progress_is_incomplete_not_success(harness):
    harness.lives += [Life("a-0", "a", bind=1, finish=11), Life("b-0", "b")]  # b never schedules
    out, m, _ = harness.run([job("a"), job("b")], stall_s=5)
    assert out.status == "incomplete"
    assert out.error.startswith("no progress for 5s with 1 job(s) not completed")
    assert m["jobs_completed"].value == 1 and m["jobs_pending_at_end"].value == 1
    assert m["queue_wait_s"].value["censored"] == 1
    # stalled ~5 s after the last change (a finished at +11), long before the 600 s timeout
    assert 16 <= harness.clock.t - T0 < 20


def test_stall_ok_accepts_expected_unschedulable_demand_with_note(harness):
    harness.lives += [Life("a-0", "a", bind=1, finish=2), Life("b-0", "b")]
    out, m, _ = harness.run([job("a", duration=1), job("b", duration=1)], stall_s=5, stall_ok=True)
    assert out.status == "succeeded"
    assert any("accepted: this scenario expects unschedulable demand" in n for n in out.semantic_notes)
    assert m["jobs_pending_at_end"].value == 1  # still reported honestly


def test_running_pods_due_to_finish_count_as_progress(harness):
    """A long job with no observable change for longer than stall_s is not a stall while it is due to run."""
    harness.lives.append(Life("a-0", "a", bind=1, finish=61))
    out, _, _ = harness.run([job("a", duration=60)], stall_s=5)
    assert out.status == "succeeded"
    assert harness.clock.t - T0 >= 61


def test_overdue_running_pod_stalls_after_duration_plus_grace(harness):
    harness.lives.append(Life("a-0", "a", bind=1))  # never completes (e.g. KWOK stage missing)
    out, _, _ = harness.run([job("a", duration=10)], stall_s=5)
    assert out.status == "incomplete"
    # bound at +1, due at +11, grace RUNNING_GRACE_S, then stall_s without change
    assert harness.clock.t - T0 >= 1 + 10 + batch.RUNNING_GRACE_S + 5


def test_new_observations_reset_the_stall_timer(harness):
    harness.lives += [Life("a-0", "a", bind=8, finish=8), Life("b-0", "b", appear=4, bind=8, finish=8)]
    out, _, _ = harness.run([job("a", duration=0), job("b", duration=0)], stall_s=5)
    assert out.status == "succeeded"


def test_non_preemption_pod_failure_is_failed(harness):
    harness.lives += [Life("a-0", "a", bind=1, finish=2, final_phase="Failed"), Life("b-0", "b", bind=1, finish=3)]
    out, m, _ = harness.run([job("a", duration=1), job("b", duration=2)], stall_s=5)
    assert out.status == "failed"
    assert out.error == "1 job(s) failed (non-preemption pod failure)"
    assert m["jobs_failed"].value == 1


def test_preempted_pod_failure_is_not_a_job_failure(harness):
    harness.lives += [Life("a-0", "a", bind=1, finish=2, final_phase="Failed", disruption="PreemptionByScheduler"),
                      Life("a-1", "a", appear=2, bind=3, finish=4)]
    out, m, _ = harness.run([job("a", duration=1)], stall_s=5)
    assert out.status == "succeeded"
    assert m["pods_preempted"].value == 1 and m["jobs_failed"].value == 0


def test_job_that_could_not_be_submitted_is_failed(harness):
    harness.fail_jobs.add("b")
    harness.lives.append(Life("a-0", "a", bind=1, finish=2))
    out, m, _ = harness.run([job("a", duration=1), job("b", duration=1)], stall_s=5)
    assert out.status == "failed"
    assert out.error == "1 job(s) could not be submitted"
    assert m["jobs_not_submitted"].value == 1 and m["jobs_submitted"].value == 1
    assert any("admission webhook denied" in n for n in out.semantic_notes)


def test_timeout_before_stall_is_timeout(harness):
    harness.lives.append(Life("a-0", "a"))  # pending forever
    out, m, _ = harness.run([job("a")], timeout=20, stall_s=1000)
    assert out.status == "timeout"
    assert out.error.startswith("scenario timed out after 20s")
    assert m["queue_wait_s"].value["censored"] == 1
    assert harness.calls[-1] == "observer.stop"


def test_timeout_during_submission(harness):
    out, m, _ = harness.run([job("a"), Job(id="late", arrival_s=100)], timeout=20, stall_s=5)
    assert out.status == "timeout"
    assert "during submission" in out.error
    assert m["jobs_not_submitted"].value == 1


def test_complete_on_placed_does_not_wait_for_completion(harness):
    harness.lives.append(Life("a-0", "a", bind=1))  # never finishes
    out, m, _ = harness.run([job("a", duration=1000)], stall_s=5, complete_on="placed")
    assert out.status == "succeeded"
    assert m["jobs_started"].value == 1 and m["jobs_completed"].value == 0
    assert harness.clock.t - T0 < 5


def test_gang_job_partially_placed_stalls(harness):
    harness.lives += [Life("g-0", "g", bind=1), Life("g-1", "g")]
    out, m, _ = harness.run([job("g", replicas=2)], stall_s=5, complete_on="placed")
    assert out.status == "incomplete"
    assert m["partial_placements_at_end"].value == 1
