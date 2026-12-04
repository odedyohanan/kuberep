"""Every catalog topology renders; virtual nodes carry the advertised capacity, labels and taints;
kind configs carry pool labels; capability matching is explicit."""

from __future__ import annotations

import pytest

from kuberep.backends import BACKENDS, backend_capabilities
from kuberep.backends.hybrid import LARGE_POD_SUBNET, HybridBackend
from kuberep.backends.kind import KindBackend
from kuberep.catalog import Catalog
from kuberep.config import Capability, NodePool, Taint, TopologySpec
from kuberep.errors import CapabilityError, ConfigError
from kuberep.state import EnvState
from kuberep.topology import (
    GPU_MODEL_LABEL,
    KWOK_TAINT,
    NODE_KIND_LABEL,
    POOL_LABEL,
    ZONE_LABEL,
    capacity,
    kind_config,
    kwok_nodes,
    summarize,
)

CATALOG = Catalog.load()
TOPOLOGIES = sorted(CATALOG.topologies)


@pytest.mark.parametrize("name", TOPOLOGIES)
def test_every_catalog_topology_renders(name: str) -> None:
    spec = CATALOG.topology(name).spec
    rows = summarize(spec)
    assert len(rows) == len(spec.pools)
    if spec.real_pools or not spec.pools:
        cfg = kind_config(spec, "img")
        assert len(cfg["nodes"]) == 1 + spec.total("real")
        assert all(n["image"] == "img" for n in cfg["nodes"])
    nodes = kwok_nodes(spec)
    assert len(nodes) == spec.total("virtual")
    assert len({n["metadata"]["name"] for n in nodes}) == len(nodes)
    for pool in spec.virtual_pools:
        mine = [n for n in nodes if n["metadata"]["labels"][POOL_LABEL] == pool.name]
        assert len(mine) == pool.count
        for n in mine:
            md = n["metadata"]
            assert md["annotations"]["kwok.x-k8s.io/node"] == "fake"
            assert md["labels"][NODE_KIND_LABEL] == "virtual"
            assert md["labels"]["kuberep.dev/owned-by"] == "kuberep"
            assert n["status"]["allocatable"] == n["status"]["capacity"] == capacity(pool)
            assert n["status"]["allocatable"]["cpu"] == pool.cpu
            assert n["status"]["allocatable"]["memory"] == pool.memory
            if pool.gpus:
                assert n["status"]["allocatable"][pool.gpu_resource] == str(pool.gpus)
                assert md["labels"][GPU_MODEL_LABEL] == pool.gpu_model
            if pool.zone:
                assert md["labels"][ZONE_LABEL] == pool.zone
            for k, v in pool.labels.items():
                assert md["labels"][k] == v
            assert n["spec"]["taints"][0] == KWOK_TAINT
            assert n["spec"]["taints"][1:] == [t.model_dump() for t in pool.taints]


def test_kind_config_labels_every_node_with_its_pool() -> None:
    spec = CATALOG.topology("three-node-dev").spec
    cfg = kind_config(spec)
    assert cfg["nodes"][0] == {"role": "control-plane", "labels": {POOL_LABEL: "system"}}
    assert [n["labels"][POOL_LABEL] for n in cfg["nodes"][1:]] == ["worker-a", "worker-b"]
    assert all(n["role"] == "worker" for n in cfg["nodes"][1:])


def test_pool_named_system_is_reserved() -> None:
    with pytest.raises(ConfigError, match="reserved"):
        kind_config(TopologySpec(pools=[NodePool(name="system", kind="real")]))


def _state(tmp_path, backend: str = "hybrid") -> EnvState:
    return EnvState(name="t", profile="p", backend=backend, cluster_name="kuberep-t",
                    kubeconfig=str(tmp_path / "kc"))


def test_hybrid_large_fleet_gets_bigger_pod_subnet(tmp_path) -> None:
    small = HybridBackend(_state(tmp_path), TopologySpec(pools=[NodePool(name="v", count=100)]))
    assert "networking" not in small.cluster_config()
    big = HybridBackend(_state(tmp_path), TopologySpec(pools=[NodePool(name="v", count=300)]))
    assert big.cluster_config()["networking"] == {"podSubnet": LARGE_POD_SUBNET}


def test_capabilities() -> None:
    gpu = TopologySpec(pools=[NodePool(name="g", gpus=8)])
    cpu = TopologySpec(pools=[NodePool(name="c")])
    assert Capability.VIRTUAL_GPUS in backend_capabilities("hybrid", gpu)
    assert Capability.VIRTUAL_GPUS in backend_capabilities("kwok", gpu)
    assert Capability.VIRTUAL_GPUS not in backend_capabilities("kwok", cpu)
    assert Capability.VIRTUAL_GPUS not in backend_capabilities("kind", gpu)  # no virtual nodes on kind
    assert Capability.REAL_NETWORK not in backend_capabilities("kwok")
    assert Capability.REAL_NETWORK in backend_capabilities("hybrid")
    assert Capability.STOP_START not in backend_capabilities("existing")
    assert set(BACKENDS) == {"kind", "kwok", "hybrid", "existing"}


def test_static_validation_rejects_bad_backend_topology_combinations(isolated_home) -> None:
    from kuberep import Lab

    with pytest.raises(CapabilityError, match="cannot host virtual pools"):
        Lab("infra-kind-single", name="x1", topology={"inline": {"pools": [{"name": "v", "kind": "virtual"}]}})
    with pytest.raises(CapabilityError, match="cannot host real pools"):
        Lab("infra-kwok-small", name="x2", topology={"inline": {"pools": [{"name": "r", "kind": "real"}]}})


def test_real_pool_taints_are_rendered_in_summary() -> None:
    spec = TopologySpec(pools=[NodePool(name="w", kind="real", taints=[Taint(key="dedicated", value="x")])])
    assert summarize(spec)[0]["taints"] == [{"key": "dedicated", "value": "x", "effect": "NoSchedule"}]
    assert KindBackend  # imported for side-effect-free construction checks below


from infra_fixtures import isolated_home  # noqa: E402,F401
