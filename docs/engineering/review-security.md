# Security, dependency and licensing review (Agent J, independent)

Scope: the working tree at `main` (67 commits ahead of `origin/main`), reviewed before the repository is
published on GitHub. I read `README.md`, `docs/architecture/overview.md`, ADR 0005, every module named in
the assignment (`safety`, `state`, `kube`, `tools`, `backends/*`, `lab`, `components/`,
`scenarios/base`, `deploy`, `execution`, `results`, `traces/store`, the CLI), the component catalog, the
vendored KWOK files, the trace catalog and its NOTICE, `pyproject.toml`, `.github/workflows/ci.yml`, and
every tracked file (`git ls-files`, 224 files) plus the full git history for leaks.

Method: I read the code and checked findings by building argument vectors and paths in Python
(`.venv/bin/python -I`, no cluster). `.venv/bin/pytest -q` passed: 204 passed, 129 deselected. I did not
create a cluster, run Docker or contact a network.

## Summary

KubeREP's main safety design holds up. Every subprocess is called with an argv list (never a shell),
every YAML load uses `safe_load`, kubectl and Helm always get an explicit `--kubeconfig`, and the
subprocess environment points `KUBECONFIG` at a file that does not exist. Managed kubeconfigs must use a
loopback server. Before KubeREP adopts or destroys a cluster it checks an environment uid marker. Trace
downloads are bounded and checked against a sha256 before KubeREP caches or reads them. No secrets,
private keys, home paths or internal/corporate names are tracked or in the git history.

The two medium findings are cases that get around these invariants:

* **J-SEC-01** Topology label keys are not validated, and they are passed to `kubectl` as
  `key=value` arguments. A label key such as `--kubeconfig` or `--selector` therefore becomes a kubectl
  flag. An experiment file can make KubeREP label nodes in a cluster other than its own, including the
  cluster in the user's default kubeconfig.
* **J-SEC-02** On an `existing` (`--allow-existing`) cluster, `kuberep deploy` / `undeploy` have no
  ownership guard. `kubectl apply` takes over any pre-existing cluster-scoped object with the same name
  (CRDs, ClusterRoles, webhooks). `undeploy` then deletes those objects, and deleting a CRD deletes every
  custom resource of that type in the cluster. The `components/` path explicitly refuses exactly this.

The rest are low or informational: fail-open checks (KWOK non-loopback publish, kind uid check when the
API is unreachable), unvalidated names used in filesystem paths, default file permissions for
credentials, supply-chain pinning (chart/manifest/image digests, CI actions, `curl | bash`), licensing
attribution gaps (Apache-2.0 text, the wheel contents, THIRD_PARTY_NOTICES coverage), and the author's
personal email address in commit metadata.

| Severity | Count |
|---|---|
| critical | 0 |
| high | 0 |
| medium | 2 |
| low | 9 |
| info | 5 |

## Findings

| ID | Severity | Area | File:line | Description | Failure / exploit scenario | Recommended fix |
|---|---|---|---|---|---|---|
| J-SEC-01 | medium | Environment safety / argv injection | `src/kuberep/config.py:74` (NodePool.labels), `config.py:52` (Taint.key), `src/kuberep/topology.py:27-33`, `src/kuberep/backends/kind.py:166-169` | Real-pool labels are rendered as `f"{k}={v}"` and appended to `kubectl --kubeconfig <env> label nodes -l kuberep.dev/pool=<p> --overwrite …`. No `--` separator is used, and label keys, values and taint keys are not validated. kubectl uses the last value of a repeated flag, so an injected `--kubeconfig=…`/`--selector=…`/`--server=…` replaces the safe one. This bypasses `assert_isolated_kubeconfig`, the loopback check and the isolated `KUBECONFIG` environment. Verified: `TopologySpec(pools=[{name: w, kind: real, labels: {"--kubeconfig": "/home/u/.kube/config", …}}])` validates, and the argv contains `--kubeconfig=/home/u/.kube/config`. | A shared experiment file (for example in a lab repository or a CI checkout where `$HOME` is predictable, such as `/home/runner` or `/root`) uses `topology: {inline: {pools: [{name: w, kind: real, labels: {"--kubeconfig": "/home/runner/.kube/config", "--selector": "kubernetes.io/os=linux"}}]}}`. `kuberep run exp.yaml` creates the kind cluster and then runs `kubectl label nodes … --overwrite kuberep.dev/pool=w kuberep.dev/node-kind=real` against every Linux node of the user's *default* cluster. This is the exact thing ADR 0005 promises never to do. | Validate label keys and values (Kubernetes qualified-name and label-value regexes) and taint keys/values/effects in `NodePool`/`Taint`. In general, reject any user- or catalog-supplied string that starts with `-` before it is placed in argv (also `uninstall.cluster_scoped` names, CRD names, release names). Prefer the Python client (`patch_node`) over `kubectl label/taint` for real nodes. Add a unit test for this. |
| J-SEC-02 | medium | Environment safety / ownership (existing clusters) | `src/kuberep/deploy.py:331-342` (check_target), `deploy.py:398-405` (apply), `deploy.py:471-476` (undeploy), `src/kuberep/lab.py:721-744` | `deploy()` runs on an `existing` backend whenever the component has no `spec.image` (existing has `real-containers` but not `image-loading`). There is no `allow_component_install` check and no ownership check for cluster-scoped objects. `kubectl apply` adds `kuberep.dev/owned-by=kuberep` to whatever same-named object already exists. `undeploy()` deletes by file (`kubectl delete -f resources.yaml`, `kubectl delete -f crds.yaml`), not by ownership. The namespace is protected (`ensure_namespace` refuses foreign namespaces), but CRDs, ClusterRoles, ClusterRoleBindings and webhook configurations are not. `components.uninstall(foreign_cluster=True)` refuses exactly this case ("no CRDs … deleting a CRD cascades to every custom resource"). | A user registers a shared dev cluster with `--allow-existing` and deploys an operator whose manifests bundle a CRD that the cluster already has (common: `servicemonitors.monitoring.coreos.com`, cert-manager CRDs) or a ClusterRole with a common name. `apply` overwrites the cluster's CRD schema or RBAC. `kuberep undeploy` then deletes the CRD, and every ServiceMonitor in every namespace goes with it. | On `existing`, require `allow_component_install` (or a separate `--allow-deploy`) before `deploy`. Before applying, check every cluster-scoped object: refuse if it exists without the owned and component labels. In `undeploy`, delete only objects that still carry `kuberep.dev/component=<name>` (for example `kubectl delete -l kuberep.dev/component=<name>` per kind), and never delete CRDs on `existing` (same rule as `uninstall`). |
| J-SEC-03 | low | Loopback binding (KWOK) | `src/kuberep/backends/kwok.py:34-47`, `kwok.py:210-219`, `kwok.py:237` | The KWOK apiserver is only bound to loopback because a generated `docker` wrapper rewrites `docker create --publish=<port>:…`. If the wrapper is bypassed (a kwokctl that calls docker by absolute path, uses a different flag form such as `-p`/`--publish <v>`, or publishes extra ports), `assert_owns_api_port` finds the non-loopback binding and only logs a warning. The check also only inspects `6443/tcp`. | After a kwokctl upgrade changes the publish form, `kuberep up scheduler-large-scale` silently publishes the apiserver on `0.0.0.0`/`[::]`. On Docker Desktop/Colima and Linux hosts this can be reachable from the LAN. Whether that grants access depends on kwokctl's authn/authz defaults, but README ("API servers are bound to loopback") would be false either way. | Make the non-loopback case a `SafetyError` at create/start time (destroy what was created). Check all published ports of `com.docker.compose.project=kwok-<name>` containers, not only the apiserver's `6443`. Keep the wrapper, and pin the kwokctl version range that `doctor` accepts. |
| J-SEC-04 | low | Environment safety / identity | `src/kuberep/lab.py:213-225`, `lab.py:362-369`, `lab.py:391-393`, `src/kuberep/backends/kind.py:195-210` | `down()` and `stop()` call `_verify_uid(..., required=False)`. If the API is unreachable (stopped cluster, stale port in the kubeconfig), the uid check is skipped, and `KindBackend.destroy()` deletes `kind` cluster `kuberep-<env>` by name and removes its labelled containers. KWOK has a `_created_here()` guard. kind and hybrid have none. | Two KubeREP homes (for example the default one and a test `KUBEREP_HOME`) both have an env `dev`. Home A's cluster was removed by hand and home B created a new `kuberep-dev`. `KUBEREP_HOME=A kuberep down -e dev -y` gets connection refused on A's old port, skips the check, and destroys B's cluster. A stopped B cluster is also destroyed, because its API is down. | When the marker cannot be read, require an extra signal before destroying, for example a docker label on the kind node containers set at create time (`kind` supports `--config` node `labels` only for k8s, but KubeREP can record the container IDs or creation timestamp in `state.json` and compare). Otherwise, refuse unless `--force` is given. Apply the same rule to `stop()`. |
| J-SEC-05 | low | Path traversal (env names) | `src/kuberep/state.py:76-82`, `state.py:85-88`, `state.py:105-108`, `state.py:123-138`, `src/kuberep/lab.py:140-147` | `validate_env_name` is only called when a `Lab` is constructed. `EnvState.load(name)`, `resolve_env` (`--env`, `KUBEREP_ENV`, the `current` file) and `Lab.attach` accept any string. After loading, `state.dir` is built from the `name` field *inside* `state.json`, and `remove()` runs `shutil.rmtree(state.dir)`. The `kubeconfig` path in `state.json` is also trusted without checks. | `kuberep down -e ../../shared/x -y`, or a crafted `state.json` whose `name` is `../../../Documents` (for example in a shared or synced `KUBEREP_HOME`), makes `down` run `rmtree` outside `~/.kuberep/envs/`. This needs an attacker-written state file or a user typo, so impact is limited. | Call `validate_env_name` in `EnvState.load`, `exists`, `from_dict` (for the `name` field) and `resolve_env`. In `remove()`, assert that `self.dir.resolve()` is inside `envs_dir().resolve()`. |
| J-SEC-06 | low | Path traversal / label values (run and trace names) | `src/kuberep/results.py:39-40`, `results.py:125`, `src/kuberep/execution.py:217-218`, `src/kuberep/traces/store.py:56-66` | The run id is `<ts>-<name[:30]>-<hex>`, and `name` (experiment `metadata.name`, `Lab.run(name=…)`, deploy and test names) is not validated. `new_run_id('../../../../tmp/evil')` gives `20261204-113759-../../../../tmp/evil-0d6d23`, so `ArtifactWriter` writes two levels above the results directory. The same string becomes the `kuberep.dev/run` label value, which Kubernetes rejects after the artifacts already exist. Trace cache paths use the unvalidated `metadata.name` and the URL basename. | Low impact, because an experiment file can already choose `artifacts.directory`. Still, a name with `/`, spaces or upper-case letters produces a half-written artifact directory and a failed run instead of a validation error. | Validate `metadata.name` for experiments, traces and other catalog kinds against a DNS-label regex in `config.py`, and sanitise `new_run_id` input to `[a-z0-9-]`. |
| J-SEC-07 | low | Secrets at rest (file modes) | `src/kuberep/state.py:69-73`, `src/kuberep/backends/kwok.py:167-170`, `kwok.py:136-139` | `KUBEREP_HOME` and the env directories are created with the process umask (typically `0755`). The KWOK env kubeconfig is copied with `write_text` (typically `0644`). The kubeconfig gives cluster-admin on a loopback apiserver, which every local user can reach. Its credentials are inline or in kwokctl's `pki/` under the same tree. `existing` sets `0600` correctly (`existing.py:42`), and kind writes its own kubeconfig as `0600`. | On a shared Linux host or CI runner, another local user reads `~/.kuberep/envs/<env>/kubeconfig` or `…/kwok/clusters/*/pki/*` and administers the KWOK cluster. | Create `KUBEREP_HOME` with mode `0700` (`mkdir(mode=0o700)` plus `chmod` on existing directories). Write every kubeconfig with `os.open(..., 0o600)` (or `chmod 0o600` right after writing). |
| J-SEC-08 | low | Supply chain (cluster components) | `src/kuberep/catalog/components/kueue.yaml:16-17`, `volcano.yaml:16-18`, `chaos-mesh.yaml:14-16`, `kai-scheduler.yaml:16-17`, `src/kuberep/components/__init__.py:100-102`, `src/kuberep/catalog/vendor/kwok-v0.8.0/kwok.yaml:2495`, `src/kuberep/scheduling/base.py:37-38`, `src/kuberep/scenarios/network.py:50`, `src/kuberep/backends/kind.py:53-56` | Kueue is installed with `kubectl apply -f https://github.com/…/v0.21.0/manifests.yaml` at runtime, without a checksum. Helm charts are pinned by version only (repository charts are mutable, and the OCI chart is not pinned by digest). Every runtime image is pinned by tag, not digest: `kwok:v0.8.0`, `pause:3.10`, `busybox:1.36`, `fortio:1.77.0`, and component images. kind node images are digest-pinned (good), but `--kubernetes-version` values not in the table fall back to an unpinned `kindest/node:<v>`. | A compromised or re-published release asset, chart or tag goes into the user's cluster unnoticed. This weakens the reproducibility claim ("image digests" are only *recorded* after the fact). | Vendor the Kueue manifest (with KWOK as the precedent), or verify a pinned sha256 before applying it. Pin the OCI chart by `@sha256:` digest and record or verify `.tgz` digests for repository charts. Pin workload and check images by digest. Log a warning when an unpinned kind node image is used. |
| J-SEC-09 | low | Supply chain (CI) | `.github/workflows/ci.yml:18-19,31-32,45` (actions), whole file (no `permissions:`), `ci.yml:48-51` | Actions are referenced by mutable major tags (`actions/checkout@v4`, `astral-sh/setup-uv@v5`). The workflow has no `permissions:` block, so the token gets the repository default. The integration job runs `curl … helm/main/scripts/get-helm-3 \| bash` (unpinned branch, and Helm 3 while the project validated Helm v4) and downloads `kind`/`kwokctl` binaries without checksum verification. | A moved tag or a compromised upstream script runs code in CI with the job's token. Today the impact is limited (no secrets, `workflow_dispatch` only for integration), but the repository is about to become public and take PRs. | Add `permissions: contents: read` at workflow level. Pin actions by commit SHA (Dependabot can keep them current). Install Helm from a versioned release tarball and verify it with sha256. Verify the kind and kwokctl downloads against their published checksums. |
| J-SEC-10 | low | Licensing (Apache-2.0 vendored files, notices) | `THIRD_PARTY_NOTICES.md:1-16`, `pyproject.toml:28-29`, `README.md` (License section) | (a) Apache-2.0 §4(a) requires a copy of the license with the redistributed KWOK files, but the repository only links to it. (b) The wheel ships `catalog/vendor/kwok-v0.8.0/` and the CC-BY trace excerpts, but not `THIRD_PARTY_NOTICES.md`: hatchling's default license-files globs (`LICEN[CS]E*`, `COPYING*`, `NOTICE*`, `AUTHORS*`) do not match it. Only `catalog/traces/NOTICE.md` travels with the package. (c) README says vendored *and bundled* files are listed in `THIRD_PARTY_NOTICES.md`, but that file does not mention the two CC-BY 4.0 trace excerpts. | A wheel or PyPI release redistributes Apache-2.0 files without the license text or attribution. | Add `LICENSES/Apache-2.0.txt` (and upstream KWOK's NOTICE file, if v0.8.0 has one). Add a section to `THIRD_PARTY_NOTICES.md` for `src/kuberep/catalog/traces/data/*` that points to `catalog/traces/NOTICE.md`. Set `[project] license-files = ["LICENSE", "THIRD_PARTY_NOTICES.md", "LICENSES/*"]`, or move the notices into the package. |
| J-SEC-11 | low | Privacy (git identity) | `git log --format='%an %ae'` | All 68 commits carry the maintainer's personal public address (67 as `Oded Yohanan`; the first commit, already on `origin/main`, as `Oded Omid Yohanan`). `LICENSE:3` also contains the full legal name. These are the only personal identifiers besides the expected `odedyohanan` handle. Every co-author trailer uses a noreply address. | Once pushed to a public repository, the email address is permanently harvestable from commit metadata. | If this is not intended, set `user.email` to the GitHub noreply address and rewrite the 67 unpushed commits before pushing (for example `git filter-repo --mailmap`). Keeping the name in `LICENSE` is normal for MIT, so that is the owner's choice. |
| J-SEC-12 | low | Privacy (redaction coverage) | `src/kuberep/tools.py:52-55`, `src/kuberep/kube.py:206-237`, `src/kuberep/execution.py:290`, `src/kuberep/deploy.py:415-416` | `redact()` only replaces the exact `Path.home()` prefix. Paths elsewhere are written verbatim into artifacts: `/tmp`, `/Volumes/…`, `/work/<user>/…`, a resolved `/private/var/…` home, or a `KUBEREP_HOME`/component directory outside `$HOME`. Examples are `deployed[].source_dir`/`rendered_dir` in `dependency-versions.json` and `commands.jsonl`. `dump_diagnostics()` writes `diagnostics/` (pod logs, events, including the user's operator logs and `kube-system` logs for deploy failures) directly, without `redact()`. | A user publishes a result directory (as `examples/results/` does) and leaks a username or internal path from outside `$HOME`, or something their operator logged. | Redact a list of prefixes (`$HOME`, its `realpath`, `KUBEREP_HOME`, CWD) and apply `redact()` to diagnostics files. Document that `diagnostics/` holds raw pod logs and should be reviewed before sharing. |
| J-SEC-13 | info | Process concurrency | `src/kuberep/execution.py:49-65`, `src/kuberep/lab.py:568-591` | The `flock` run lock only wraps `execute()`. `reset`, `use_scheduling_stack`, `deploy`, `stop` and `down` from a second process do not take it. A `kuberep reset` during a run deletes the workload namespace under the running experiment. This only affects KubeREP-owned objects. | A corrupted or failed run. No foreign objects are touched. | Take the same lock (blocking, with a timeout) in the mutating Lab methods. |
| J-SEC-14 | info | Temp files | `src/kuberep/components/__init__.py:96-98` | The Helm values file is created with `NamedTemporaryFile(delete=False)` and never removed, so one `/tmp/*.yaml` is left per Helm install. The contents are catalog values, not secrets. | Clutter in the temporary directory. User-supplied catalog values could hold secrets. | Delete it in a `finally` block, or pass values with `--set-json`/stdin (`-f -`). |
| J-SEC-15 | info | Dependencies | `pyproject.toml:8-13,16` | Runtime dependencies have no upper bound except pydantic (`typer>=0.12`, `pyyaml>=6.0`, `kubernetes>=30.1.0`). The repository has no lock file. | A future major release of typer or kubernetes breaks installs. This is not a security issue on its own. | Add `<next-major` caps or commit a `uv.lock` for the dev and CI environments. |
| J-SEC-16 | info | Publication hygiene | `initial-prompt.md`, `docs/engineering/development-plan.md:14-15`, `docs/engineering/evidence/*.md` | `initial-prompt.md` (75 KB, the original assignment text) and the engineering evidence are tracked and will be public. They name no proxy vendor, corporation, host or user. They do say the development network uses a TLS-intercepting proxy whose CA was added "with the user's permission". | None found. This item only documents what will be published. | Owner decision: keep or move `initial-prompt.md`. Nothing else needs to change. |
| J-SEC-17 | info | Trust boundary (catalog and plugins) | `src/kuberep/components/__init__.py:202-226`, catalog loader (`KUBEREP_CATALOG_PATH`, `KUBEREP_PLUGINS`) | User catalogs and plugins are trusted the same way as code. Plugins are imported. Catalog `uninstall.cluster_scoped`, `crds` and `release` strings go into kubectl/helm argv unvalidated (for example `clusterrole/--all`). Trace `source.url` may use any urllib scheme. Its integrity is still enforced by sha256, so this is safe. | Only relevant if users load catalogs from untrusted sources. | Document that catalog directories and plugins are code. The leading-`-` check from J-SEC-01 also covers this. |

## Verified safe (with evidence)

### Environment isolation

* **Default kubeconfig is never used implicitly.** `tools.run` (`tools.py:99-106`) sets
  `KUBECONFIG=$KUBEREP_HOME/no-default-kubeconfig/config`, a path that is never created, plus
  `KUBECACHEDIR` and `HELM_CACHE_HOME` under `KUBEREP_HOME` for every subprocess. `Kube.kubectl` and
  `Kube.helm` always pass `--kubeconfig <env>` (`kube.py:52-62`). `Kube.__init__` refuses
  `~/.kube/config` and every `$KUBECONFIG` entry after `resolve()` (`safety.py:32-47`, `kube.py:37`).
  `tools.tool_version` (`tools.py:123-143`) runs only `version` commands and does not read cluster
  credentials.
* **kwokctl isolation.** It runs with `--kubeconfig <env>/kwok/kwokctl-kubeconfig.yaml`, `KWOK_WORKDIR`
  inside the env directory, and a sha256 before/after guard on the default kubeconfig files
  (`kwok.py:125-131`). The cluster kubeconfig is copied from the env's own workdir (`kwok.py:167-170`).
* **Loopback-only managed clusters.** `assert_local_cluster` (`safety.py:64-76`) runs after
  `create` and `start` and on every `Lab.kube` access (`lab.py:191-198`, `lab.py:276`,
  `kind.py:106,193`, `kwok.py:171`). Unit tests cover `0.0.0.0`, RFC1918 and hostnames
  (`tests/unit/test_infra_safety.py:23-35`). The kind config does not override `apiServerAddress`
  (`topology.py:88-108`), so kind's `127.0.0.1` default applies.
* **KWOK loopback wrapper.** The shell script only rewrites host-IP-less `--publish=` arguments of
  `docker create`, preserves every other argument through the `set --` rotation, and is unit-tested
  (`test_infra_safety.py:133-150`). The only gap is that a bypass is warned about instead of refused
  (J-SEC-03).
* **Port TOCTOU.** `free_host_port` (`docker.py:105-118`) can race with another process, but
  `assert_owns_api_port` (`kwok.py:210-227`) checks that the kubeconfig port is published by *this*
  cluster's apiserver container and raises `SafetyError` otherwise.
* **Cluster identity and adoption.** Cluster names get the `kuberep-` prefix, enforced in
  `Backend.__init__` (`base.py:27-28`). `up` refuses a pre-existing same-named cluster
  (`lab.py:247-253`). A fresh cluster gets a new uid in `kube-system/kuberep-env`, which is verified on
  resume, start and attach (`lab.py:213-233`, `lab.py:278-282`). KWOK `destroy` refuses clusters that
  this `KUBEREP_HOME` did not create (`kwok.py:239-250`).
* **Container removal.** It only targets containers whose exact label matches
  `io.x-k8s.kind.cluster=<name>` and whose name starts with the cluster name (`kind.py:176-177`), or
  `com.docker.compose.project=kwok-<name>` (`kwok.py:115-117`).
* **`--allow-existing`.** A kubeconfig is refused without `allow_existing` and an explicit `--context`
  (`lab.py:91-99`). Only a minified, flattened copy of that one context is stored with mode `0600`
  (`existing.py:27-42`). `existing` never creates, stops, starts, re-topologizes or destroys the cluster
  (`existing.py:47-66`, `lab.py:121-123`). `recreate` is refused (`lab.py:541-545`). Component install
  needs `--allow-component-install`, and components that are already present are detected and never
  overwritten (`lab.py:425-450`, `components/__init__.py:155-179`). Foreign uninstall only removes
  KubeREP's own Helm release and never CRDs or namespaces (`components/__init__.py:189-201`). The
  remaining gap is `deploy` (J-SEC-02).
* **Label and namespace scoping of cleanup.**
  * `ensure_namespace` never adopts an unlabelled namespace (`kube.py:85-95`).
  * `reset` deletes `kuberep-workloads` only after `assert_owned` and deletes PriorityClasses only by
    `kuberep.dev/owned-by=kuberep` (`lab.py:568-591`).
  * Stack teardowns select by run label, or by owned label for `*` (`stack_kueue.py:242-258`,
    `stack_volcano.py:84-96`).
  * Runner cleanup deletes only `kuberep.dev/run=<id>` objects in the workload namespace
    (`scenarios/base.py:61-79`).
  * Functional checks create `kuberep-check` with `ensure_namespace` *before* their `try/finally`
    cleanup (`scheduling/checks.py:94,152,263`).
  * `undeploy` deletes the namespace only if it carries `kuberep.dev/component=<name>`
    (`deploy.py:477-481`).
  * Manifests that ship `Namespace` objects or objects in other namespaces are rejected
    (`deploy.py:233-241`).
  * Selector injection through run names cannot widen a delete: the `kuberep.dev/run=<id>` term is always
    present and selector terms are ANDed.

### Command execution and parsing

* **No shell.** The repository has no `shell=True`, `os.system`, `Popen` with a string, `eval` or
  `exec` (`grep` over `src/` and `examples/`). All `subprocess.run` calls use lists
  (`tools.py:111`, `tools.py:135`, `execution.py:111-116`). The two `sh -c` container commands are
  constants or typed floats (`scheduling/base.py:141`, where `duration_s` is a pydantic `float`;
  `scenarios/network.py:222-235`). `echo_delay` only reaches a URL query string inside the cluster.
  Docker build arguments, Dockerfile and context paths are separate argv elements
  (`deploy.py:300-305`).
* **YAML and JSON.** Every YAML read in `src/` uses `yaml.safe_load` or `safe_load_all`
  (`grep -E "yaml\.(load|full_load|unsafe_load|load_all)\b"` returns no matches). Dumps use
  `safe_dump`/`safe_dump_all`. No `pickle`.
* **TLS.** There is no `verify=False`, `CERT_NONE` or `insecure-skip-tls-verify` anywhere. Trace fetch
  uses `ssl.create_default_context()`, which honours `SSL_CERT_FILE` and `SSL_CERT_DIR`, and
  `KUBEREP_EXTRA_CA_FILE` only *adds* a CA (`traces/store.py:108-113`). kind nodes get the extra CA only
  when the variable is set, and a missing file is a `ConfigError` (`kind.py:126-141`).
* **Trace fetch** (`traces/store.py:116-171`):
  * Downloads happen only through an explicit `fetch`. `require_local` never downloads.
  * Size is bounded by `Content-Length` and by a streaming counter (≤ 2 GiB, or `size_bytes × 1.05`).
  * The sha256 is computed while streaming, and the `.part` file is removed on mismatch, error or
    interrupt before anything is cached.
  * Cached and bundled files are re-verified before every use (`require_local`, `fetch`).
  * `tar.gz` members are streamed with `extractfile` and never extracted to disk, so tar path traversal
    cannot happen (`store.py:195-205`). There is no zip handling.
  * The catalog schema requires a 64-hex `sha256` (`config.py:299`).
  * Every remote URL in `traces.yaml` is HTTPS, and GitHub sources are pinned to commit SHAs.

### Secrets and privacy

* **Artifacts.** `ArtifactWriter` runs every JSON, YAML, JSONL, text and CSV artifact through
  `redact()` (`results.py:136-146`). The command journal redacts each argument (`tools.py:38-39`).
  Diagnostics collect nodes, pods, events, version and pod logs only. **No Secrets, ConfigMaps or
  ServiceAccount tokens are dumped** (`kube.py:206-237`).
* **Tracked files.** I grepped all 224 tracked files for `/Users/`, `/home/`, `/private/var`,
  the local username, emails other than noreply, RFC1918 and public IPs, `MacBook` and hostnames,
  private-key and certificate headers, `client-key-data`, `ghp_`/`github_pat_`/`AKIA`/`xox?-`/`sk-`
  tokens, JWTs, and employer and TLS-proxy vendor names (a list of common vendors). The only hits are test fixtures
  (`token: fake-token`, `172.21.0.2` in a recorded fortio fixture, `192.168.1.10` in a safety test), the
  generic `/var/folders` mention in docs, and `.svc.cluster.local` URLs.
* **Git history.** `git log --all -p` contains no added lines with `/Users/`, `/home/<user>`, the local username,
  private keys, `client-key-data` or `@gmail`. Personal identifiers appear only in commit metadata and
  `LICENSE` (J-SEC-11).
* **`examples/results/`.** Paths are relative (`.kuberep/envs/net-f/kubeconfig`,
  `results/<id>`). `environment.json` contains only OS, kernel release, architecture and tool versions.
  There is no `git_revision`, `source_dir` or hostname.
* **`.gitignore`.** It excludes `results/`, `.kuberep/`, `.venv*/`, `.claude/settings.local.json` and
  `.claude/worktrees/`. `git ls-files` contains none of them.

### Dependencies and pinning

* kind node images are pinned by digest for v1.35.8, v1.36.4 and v1.37.0 (`kind.py:21-25`).
* The KWOK manifests and stages are vendored and checksummed into every result
  (`execution.py:153-156`).
* Every Helm chart and manifest has an exact version, and no `latest` tag is used anywhere in `src/`.
* The example operator base image is pinned by index digest (`examples/operator/Dockerfile:3`) and runs
  as non-root.

### Licensing

* The project is MIT (`LICENSE`). The vendored KWOK v0.8.0 files are Apache-2.0, which is compatible.
  The derived `stage-node.yaml` carries a header describing the extraction (Apache §4(b)). Full license
  text and packaging are covered by J-SEC-10.
* The bundled trace excerpts are CC BY 4.0 (Alibaba v2020 and Google 2011). `catalog/traces/NOTICE.md`
  meets the attribution terms: creator, license and URL, source URL with checksum, a statement that the
  data was modified ("subset only … no values altered"), and the requested citations. The same metadata
  is in `traces.yaml`. The Alibaba v2023 dataset, which has no license file and research-only terms, is
  correctly `redistributable: false` and download-only. Azure 2023 (CC BY 4.0) is download-only.
* `synthetic-jobs.csv` is generated by the project and covered by MIT. The fortio fixtures under
  `tests/fixtures/` are recorded tool output, not copyrighted third-party works.
* Runtime-pulled tools, charts and images (kind, kwokctl, Helm, Volcano, Kueue, KAI, Chaos Mesh, fortio,
  busybox, pause) are not redistributed and are listed in `docs/research/licensing.md`.

### Tests

* `.venv/bin/pytest -q`: 204 passed, 129 deselected (integration and acceptance markers), 10.6 s.
