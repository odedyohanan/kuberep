# Troubleshooting

Start with `kuberep doctor` (add `--json` for machine-readable output). It reports tool versions,
the Docker VM's CPUs / memory / memory in use, registry reachability and whether each catalog
profile fits into the memory that is currently free.

Exit codes: 0 ok, 1 runtime/experiment failure, 2 invalid configuration, 3 missing prerequisite,
4 safety refusal, 130 interrupted.

## Image pulls fail with `x509: certificate signed by unknown authority`

Typical behind a TLS-intercepting proxy (corporate network, security appliance). Two places need
to trust the proxy's CA:

1. **The Docker VM** (pulls of kind node images and kwokctl control-plane images). Install the CA
   into the VM's trust store and restart the daemon, e.g. for Colima:
   `colima ssh -- sudo sh -c 'cp /path/ca.pem /usr/local/share/ca-certificates/proxy.crt && update-ca-certificates && systemctl restart docker'`
   (Docker Desktop: add the CA to the macOS keychain and restart Docker Desktop).
2. **containerd inside every kind node** (pulls of workload/component images). Set
   `KUBEREP_EXTRA_CA_FILE=/path/ca.pem`; the kind/hybrid backend copies it into each node,
   runs `update-ca-certificates` and restarts containerd before anything is installed. It is
   off by default and also re-applied for nodes of new clusters only.

Python tools (`kuberep traces fetch`, `doctor`'s registry probe) use Python's CA store; set
`SSL_CERT_FILE` to a bundle that includes the CA.

## kind node fails: "Too many open files" / "could not find a log line ... Multi-User System"

Each kind node runs systemd, containerd and kubelet, which use inotify instances. The default
limit in many Docker VMs is `fs.inotify.max_user_instances=128`, which a handful of kind clusters
exhaust. KubeREP detects this and exits with code 3. Fix: delete clusters you no longer need
(`kuberep status --all`, `kind get clusters`) or raise the limits inside the VM, e.g.

```
colima ssh -- sudo sysctl -w fs.inotify.max_user_instances=512 fs.inotify.max_user_watches=524288
```

(not persistent across VM restarts; add it to the VM's provisioning to persist it). kwok
environments are not affected (no systemd).

## kwok: "apiserver container ... is not healthy" with "is a directory" in its log

kwokctl bind-mounts certificates and kubeconfigs from `KUBEREP_HOME` into the control-plane
containers. On macOS the Docker VM (Docker Desktop, Colima) only sees shared directories (by
default the home directory); files elsewhere, e.g. a temp dir under `/var/folders`, appear as
empty directories in the container and the apiserver crash-loops. KubeREP watches the
container's restart count, fails within seconds and prints this hint. Fix: put `KUBEREP_HOME`
under a shared directory (the default `~/.kuberep` is fine) or share the directory with the VM.

## Docker is not reachable

`error: the Docker-compatible container runtime is not reachable (DOCKER_HOST=...)`: start
Docker Desktop / `colima start`; check `docker info`, `docker context ls` and that `DOCKER_HOST`
(if set) points at a live socket.

## Not enough memory / Docker VM sizing

`kuberep up` estimates the environment's container memory (from the profile's measured
`spec.resources`, else a per-backend model) and refuses to start when it exceeds the memory
currently free in the Docker VM. Options: shrink the topology (`-t fleet.count=50`), stop or
destroy other environments, or enlarge the VM (e.g. `colima stop && colima start --cpu 8
--memory 16`). `KUBEREP_SKIP_RESOURCE_CHECK=1` starts anyway. Measured footprints are in
`docs/resource-requirements.md`; 8 GiB is enough for any single built-in environment, the
hybrid profiles with Volcano/Kueue need more than the bare backend numbers.

## kwok environment never becomes ready / "apiserver container ... is not running"

KubeREP shows the apiserver container's last log lines. Common causes: a host-port collision
(KubeREP now picks a free port itself and verifies that the kubeconfig points at its own
apiserver), images that cannot be pulled (see the TLS section) or a Kubernetes version without
published images (`--kubernetes-version` must exist on `registry.k8s.io`).

## "a cluster named 'kuberep-X' already exists but is not recorded"

The cluster belongs to another `KUBEREP_HOME` (e.g. a test run) or survived a crash before its
state was written. KubeREP never adopts it. Choose another `--name`, or if you are sure it is
stale, delete it yourself: `kind delete cluster --name kuberep-X` (kind/hybrid) or remove its
containers (`docker ps -a --filter label=com.docker.compose.project=kwok-kuberep-X`).

## "cluster ... belongs to another KubeREP environment"

The env-uid ConfigMap `kube-system/kuberep-env` does not match `state.json`: the cluster was
re-created from somewhere else under the same name. KubeREP refuses to stop/destroy it.

## Stale environments and leftover clusters

```
kuberep status --all                       # environments known to this KUBEREP_HOME
kuberep down -e NAME -y                    # also removes leftover labelled containers
kind get clusters | grep '^kuberep-'       # kind/hybrid clusters on this Docker host
docker ps -a --filter label=io.x-k8s.kind.cluster --format '{{.Names}}'
docker ps -a --format '{{.Names}}' | grep '^kwok-kuberep-'   # kwok control planes
```

An environment whose state says `destroyed` (e.g. after a failed `up`) only keeps its
`failed-diagnostics/`; `kuberep down -e NAME` removes the directory, and the name can be reused.
Only delete clusters/containers you created; on a shared Docker host other users' clusters look
the same.

## `kuberep start` prints connection warnings / waits

Right after `docker start` the apiserver refuses TLS connections for a few seconds. KubeREP
treats this as transient and waits (up to 5 minutes) for all nodes to be Ready.

## Stopped kind clusters with several nodes

Validated: a 3-node kind cluster and a hybrid cluster with 100 virtual nodes were all Ready
again after `kuberep stop` / `kuberep start` (start 4-6 s). Node IPs are not guaranteed to be
kept across a Docker daemon restart; if nodes stay NotReady after `kuberep start`, recreate the
environment (`kuberep down` + `kuberep up`). kwok clusters are not affected.
