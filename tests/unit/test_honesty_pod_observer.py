"""``PodObserver._update`` transitions and the final reconciliation pass, with fake pod objects (no cluster)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from kubernetes.client.rest import ApiException

from kuberep.observe.pods import PodObserver
from kuberep.observe.scheduling import compute
from kuberep.workloads.model import BatchWorkload, Job

CREATED = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
SCHEDULED = datetime(2026, 1, 1, 12, 0, 1, tzinfo=UTC)


def cond(type_: str, status: str, reason: str | None = None, message: str | None = None, at: datetime | None = None):
    return SimpleNamespace(type=type_, status=status, reason=reason, message=message, last_transition_time=at)


def fake_pod(name: str = "p0", *, job: str = "job-0000", node: str | None = None, phase: str = "Pending",
             conditions: list | None = None, requests: dict | None = None):
    res = SimpleNamespace(requests=requests if requests is not None else {"cpu": "500m", "nvidia.com/gpu": "1"})
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name, labels={"kuberep.dev/job": job, "kuberep.dev/run": "r1"},
                                 creation_timestamp=CREATED, resource_version="1"),
        spec=SimpleNamespace(node_name=node, containers=[SimpleNamespace(resources=res)]),
        status=SimpleNamespace(phase=phase, conditions=conditions or []),
    )


def observer(kube=None) -> PodObserver:
    return PodObserver(kube, "kuberep-workloads", "kuberep.dev/run=r1")


def test_first_sighting_records_identity_requests_and_server_time():
    o = observer()
    o._update(fake_pod(), 10.0)
    rec = o.pods["p0"]
    assert rec.job == "job-0000"
    assert rec.requests == {"cpu": "500m", "nvidia.com/gpu": "1"}
    assert rec.seen_created == 10.0
    assert rec.server_created == CREATED.isoformat()
    assert rec.observed_via == "watch"
    assert rec.seen_bound is None and rec.node is None and rec.bound_via is None
    assert rec.phase == "Pending"
    assert not rec.active


def test_bind_run_finish_timestamps_are_set_once():
    o = observer()
    o._update(fake_pod(), 10.0)
    o._update(fake_pod(node="n1", conditions=[cond("PodScheduled", "True", at=SCHEDULED)]), 11.0)
    o._update(fake_pod(node="n1", phase="Running"), 12.0)
    o._update(fake_pod(node="n1", phase="Running"), 13.0)  # repeated event: no change
    rec = o.pods["p0"]
    assert (rec.seen_created, rec.seen_bound, rec.seen_running) == (10.0, 11.0, 12.0)
    assert rec.node == "n1" and rec.bound_via == "watch"
    assert rec.server_scheduled == SCHEDULED.isoformat()
    assert rec.active
    o._update(fake_pod(node="n1", phase="Succeeded"), 20.0)
    o._update(fake_pod(node="n1", phase="Succeeded"), 25.0)
    assert rec.seen_finished == 20.0 and rec.phase == "Succeeded"
    assert not rec.active  # finished pods hold no resources
    assert rec.seen_created == 10.0  # creation never re-stamped


def test_failed_phase_counts_as_finished():
    o = observer()
    o._update(fake_pod(node="n1", phase="Failed"), 5.0)
    rec = o.pods["p0"]
    assert rec.seen_finished == 5.0 and rec.phase == "Failed"
    assert not rec.preempted


def test_deletion_is_recorded_once_and_record_is_kept():
    o = observer()
    o._update(fake_pod(node="n1", phase="Running"), 1.0)
    o._update(fake_pod(node="n1", phase="Running"), 4.0, deleted=True)
    o._update(fake_pod(node="n1", phase="Running"), 6.0, deleted=True)
    rec = o.pods["p0"]
    assert rec.seen_deleted == 4.0
    assert rec.seen_finished is None
    assert not rec.active
    assert [r.name for r in o.snapshot()] == ["p0"]


def test_disruption_target_marks_preempted_with_reason():
    o = observer()
    o._update(fake_pod(node="n1", phase="Running"), 1.0)
    assert not o.pods["p0"].preempted
    o._update(fake_pod(node="n1", phase="Failed",
                       conditions=[cond("DisruptionTarget", "True", reason="PreemptionByScheduler")]), 2.0)
    rec = o.pods["p0"]
    assert rec.preempted and rec.disruption_reason == "PreemptionByScheduler"
    # first reason sticks
    o._update(fake_pod(node="n1", phase="Failed", conditions=[cond("DisruptionTarget", "True", reason="Other")]), 3.0)
    assert rec.disruption_reason == "PreemptionByScheduler"


def test_disruption_target_false_or_without_reason():
    o = observer()
    o._update(fake_pod("a", conditions=[cond("DisruptionTarget", "False", reason="X")]), 1.0)
    o._update(fake_pod("b", conditions=[cond("DisruptionTarget", "True")]), 1.0)
    assert not o.pods["a"].preempted
    assert o.pods["b"].disruption_reason == "DisruptionTarget"


def test_unschedulable_reason_is_truncated():
    o = observer()
    o._update(fake_pod(conditions=[cond("PodScheduled", "False", reason="Unschedulable", message="x" * 500)]), 1.0)
    assert o.pods["p0"].unschedulable_reason == "x" * 300


def test_bound_via_list_when_binding_first_seen_on_relist():
    """K-CODE-03: created via the watch, bound only seen on a relist -> excluded from latency."""
    o = observer()
    o._update(fake_pod(), 100.0)                                  # watch ADDED
    o._update(fake_pod(node="n1", phase="Running"), 140.0, via="list")  # relist after a watch gap
    rec = o.pods["p0"]
    assert rec.observed_via == "watch"
    assert rec.bound_via == "list"
    assert rec.seen_bound == 140.0
    wl = BatchWorkload(name="t", generator="test", jobs=[Job(id="job-0000", arrival_s=0)])
    ms, _ = compute(wl, {"job-0000": 99.0}, o.snapshot(), {}, [], "virtual", stack_has_admission=False)
    lat = next(m for m in ms if m.name == "pod_scheduling_latency_s")
    assert lat.value["count"] == 0
    assert lat.reason and lat.reason.startswith("1 pod(s) excluded")


def test_pod_first_seen_on_list_is_marked():
    o = observer()
    o._update(fake_pod(node="n1"), 5.0, via="list")
    rec = o.pods["p0"]
    assert rec.observed_via == "list" and rec.bound_via == "list"
    # later watch events do not upgrade the provenance
    o._update(fake_pod(node="n1", phase="Running"), 6.0)
    assert rec.observed_via == "list" and rec.bound_via == "list"


def test_snapshot_is_a_copy():
    o = observer()
    o._update(fake_pod(), 1.0)
    snap = o.snapshot()
    o._update(fake_pod(node="n1"), 2.0)
    assert snap[0].seen_bound is None
    assert o.pods["p0"].seen_bound == 2.0


def test_stop_final_list_records_late_transitions_and_vanished_pods(monkeypatch):
    from kuberep.observe import pods as pods_mod

    monkeypatch.setattr(pods_mod, "now", lambda: 50.0)
    listed = [fake_pod("survivor", node="n1", phase="Succeeded"), fake_pod("late", node="n2")]
    core = SimpleNamespace(list_namespaced_pod=lambda ns, label_selector: SimpleNamespace(
        items=listed, metadata=SimpleNamespace(resource_version="9")))
    o = observer(SimpleNamespace(core=core))
    o._update(fake_pod("survivor", node="n1", phase="Running"), 10.0)
    o._update(fake_pod("vanished", node="n1", phase="Running"), 10.0)
    o.stop()
    assert o.pods["survivor"].seen_finished == 50.0
    assert o.pods["survivor"].seen_deleted is None
    assert o.pods["vanished"].seen_deleted == 50.0  # missing from the final list, no DELETED event seen
    late = o.pods["late"]
    assert late.observed_via == "list" and late.bound_via == "list" and late.seen_created == 50.0
    assert o.errors == []


def test_watch_gap_relist_is_counted_and_marks_bindings_as_list(monkeypatch):
    """410 Gone -> relist: the relist counts in ``relists`` and a binding first seen there gets bound_via='list'."""
    from kuberep.observe import pods as pods_mod

    clock = iter([1.0, 2.0, 40.0, 41.0])
    monkeypatch.setattr(pods_mod, "now", lambda: next(clock))
    lists = iter([[], [fake_pod(node="n1", phase="Running")]])
    o = observer()

    def list_pods(ns, label_selector, **kw):
        return SimpleNamespace(items=next(lists), metadata=SimpleNamespace(resource_version="1"))

    o.kube = SimpleNamespace(core=SimpleNamespace(list_namespaced_pod=list_pods))
    streams = iter(["first", "second"])

    class FakeWatch:
        def stream(self, fn, ns, **kw):
            which = next(streams)
            if which == "first":
                yield {"type": "ADDED", "object": fake_pod()}
                raise ApiException(status=410, reason="Gone")
            o._stop.set()
            return

        def stop(self):
            pass

    monkeypatch.setattr(pods_mod, "watch", SimpleNamespace(Watch=FakeWatch))
    o._run()
    rec = o.pods["p0"]
    assert o.relists == 1
    assert o.errors == []  # 410 is an expected resync, not an error
    assert rec.observed_via == "watch" and rec.seen_created == 2.0
    assert rec.bound_via == "list" and rec.seen_bound == 40.0
