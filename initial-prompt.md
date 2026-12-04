# Autonomous Multi-Agent Engineering Project: Kubernetes Reproducible Experimentation Platform

## 1. Mission

Design, implement, integrate, test, document, and independently review a reusable, configurable, local-first Kubernetes experimentation platform.

Working project name: **KubeREP — Kubernetes Reproducible Experimentation Platform**.

You are responsible for delivering a functioning software product, not merely an architecture proposal, proof of concept, collection of scripts, or implementation plan.

The project is also an experiment in autonomous multi-agent software engineering. You are expected to perform the entire software development lifecycle without requiring human architectural decisions, intermediate approvals, manual code reviews, or implementation guidance.

Act as an autonomous engineering organization consisting of architects, researchers, software engineers, infrastructure engineers, QA engineers, and independent reviewers.

Make reasonable engineering decisions independently. Validate assumptions through research and practical experiments.

Do not stop after producing a plan. Continue through implementation, integration, execution, testing, review, and remediation.

---

## 2. Problem Statement

Developing experimental Kubernetes infrastructure components involves substantial repetitive overhead.

An engineer interested in developing a Kubernetes operator, controller, scheduler, autoscaler, networking mechanism, or distributed system component must frequently:

- Provision infrastructure.
- Rent cloud virtual machines.
- Create Kubernetes clusters.
- Configure node topologies.
- Write Kubernetes manifests.
- Configure Helm charts.
- Install infrastructure dependencies.
- Configure networking.
- Generate workloads.
- Configure observability.
- Collect metrics.
- Prepare reproducible test scenarios.
- Debug the experimental environment itself.

Tools such as Kind, KWOK, K3s, Helm, and existing Kubernetes testing frameworks solve individual parts of this problem.

However, engineers must still assemble, configure, understand, integrate, and validate these building blocks for each new project.

AI-generated manifests and scripts do not eliminate this overhead. Generated infrastructure still requires verification, debugging, integration, and understanding.

The objective is to eliminate repetitive infrastructure engineering from the experimental workflow as much as reasonably possible.

An engineer should be able to focus primarily on the component or hypothesis being investigated.

The infrastructure should already exist as a reusable, validated engineering asset.

---

## 3. Product Vision

Build a platform that provides a catalog of ready-to-use, independently validated experimental Kubernetes environments.

A researcher or engineer should be able to:

1. Select an environment profile.
2. Start the environment locally.
3. Deploy the component under development.
4. Select an existing workload or experiment scenario.
5. Execute the experiment.
6. Collect and inspect the results.
7. Reset the environment.
8. Modify the component or configuration.
9. Repeat the experiment.

The experience should resemble Testcontainers, but for Kubernetes infrastructure research and development rather than application integration testing.

The platform should make the following questions largely unnecessary for common experimental scenarios:

- Which infrastructure do I need?
- Which manifests should I write?
- How should I configure Helm?
- How should I generate workloads?
- How should I install this scheduler?
- How should I create a realistic node topology?
- How do I collect the relevant metrics?
- How do I clean up the experimental environment?
- Do I need to rent a virtual machine?

The primary success metric is the reduction of time, effort, and cognitive overhead between an engineering hypothesis and its first meaningful experimental execution.

### Product positioning

KubeREP is not intended to become:

- Another Kubernetes distribution.
- Another container runtime.
- Another Kubernetes scheduler.
- Another general-purpose infrastructure-as-code framework.
- Another Helm replacement.
- Another implementation of KWOK.
- Another implementation of Prometheus.
- Another implementation of Testcontainers.

KubeREP should provide the missing composition, abstraction, validation, and experimentation layer above existing technologies.

---

## 4. Core Architectural Principles

### 4.1 Local-first

Common experiments must run on a developer workstation without requiring:

- Cloud accounts.
- Paid infrastructure.
- Physical Kubernetes worker machines.
- Physical GPUs.
- Managed Kubernetes services.

Prioritize compatibility with:

- macOS ARM64, including Apple Silicon.
- Linux ARM64.
- Linux AMD64.

Container-based Linux environments on macOS are acceptable.

Detect platform limitations explicitly. Do not claim cross-platform support unless it has been validated.

### 4.2 Reuse before implementation

Do not implement functionality from scratch when a suitable, maintainable open-source implementation already exists.

Prefer, in this order where technically appropriate:

1. Existing public APIs and libraries.
2. Existing executable tools.
3. Existing container images.
4. Existing Kubernetes operators and controllers.
5. Existing manifests and Helm charts.
6. Adaptation of reusable upstream implementation.
7. Original implementation where no suitable solution exists.

Avoid unnecessary wrappers around tools that already provide an adequate abstraction.

### 4.3 Configuration over infrastructure development

Users should configure experiments rather than repeatedly implement infrastructure.

Common scenarios should be expressible through:

- Declarative YAML configuration.
- A typed Python API.
- A simple CLI.

Advanced users must retain access to the underlying Kubernetes resources and configuration.

### 4.4 Validated building blocks

A catalog entry is not merely a collection of manifests.

Each catalog entry must have:

- Explicit dependencies.
- Compatible dependency versions.
- Resource requirements.
- Installation procedures.
- Readiness checks.
- Functional verification.
- Cleanup procedures.
- Known limitations.
- Automated tests.
- Usage documentation.

### 4.5 Reproducibility

Experiments must record enough information to be independently repeated.

Capture:

- Configuration.
- Component versions.
- Container image references.
- Random seeds.
- Workload definitions.
- Trace sources.
- Trace checksums.
- Cluster topology.
- Experiment parameters.
- Relevant environment information.
- Metrics.
- Execution status.
- Errors and limitations.

Reproducibility does not necessarily imply bit-for-bit determinism. Explicitly distinguish deterministic inputs from nondeterministic system behavior.

### 4.6 Composability

Environment profiles, infrastructure backends, components, workloads, scenarios, traces, and metrics collectors should be independently reusable.

Avoid tightly coupling the framework to a single Kubernetes distribution, scheduler, workload generator, or observability stack.

### 4.7 Transparency

Do not create abstractions that make infrastructure behavior impossible to inspect.

Users must be able to access:

- Generated manifests.
- Helm values.
- Kubernetes events.
- Component logs.
- Kubernetes API configuration.
- Effective experiment configuration.
- Raw metrics.
- Underlying commands when appropriate.

### 4.8 Progressive complexity

A basic experiment should require minimal configuration.

Complex experiments should remain possible without changing the framework architecture.

Use sensible defaults, validated presets, and optional advanced configuration.

---

## 5. Mandatory Autonomous Multi-Agent Development Model

Create and coordinate a multi-agent engineering team.

Use Claude Code Agent Teams when available. If Agent Teams are unavailable, use independent subagents and isolated Git worktrees where appropriate.

Do not simulate multi-agent development merely by assigning yourself multiple role names.

Use actual independent agent executions where the available environment supports them.

If independent agents cannot be started, report this as a limitation and continue with the strongest available alternative. Do not falsely claim that independent reviews occurred.

### 5.1 Team roles

Establish the following roles. Roles may be combined when practical, but implementation and final verification must remain independent wherever possible.

#### Agent A — Principal Architect / Technical Lead

Responsibilities:

- Overall architecture.
- Domain model.
- Public API contracts.
- Component boundaries.
- Dependency decisions.
- Technical roadmap.
- Architecture decision records.
- Integration coordination.
- Resolution of conflicting design proposals.

This agent owns the overall project outcome.

#### Agent B — Open-Source Research and Technology Evaluation

Responsibilities:

- Investigate existing open-source projects.
- Examine source code and documentation.
- Evaluate maturity and maintenance.
- Evaluate licenses.
- Identify reusable implementation.
- Identify runtime dependencies.
- Identify architectural references.
- Evaluate ARM64 compatibility.
- Identify integration risks.
- Recommend build-versus-reuse decisions.

Do not rely exclusively on README files.

#### Agent C — Infrastructure and Cluster Lifecycle Engineer

Responsibilities:

- Kind integration.
- KWOK integration.
- Cluster provisioning.
- Existing-cluster integration where feasible.
- Node topology management.
- Cluster readiness.
- Local registry integration where needed.
- Lifecycle management.
- Resource cleanup.
- Platform compatibility.

#### Agent D — Scheduling Systems Engineer

Responsibilities:

- Default Kubernetes Scheduler.
- Volcano.
- Kueue.
- Scheduler and workload admission adapters.
- Batch workloads.
- Queue configuration.
- GPU resource topology.
- Scheduling experiment scenarios.
- Scheduler-specific validation.

#### Agent E — Workload and Trace Engineer

Responsibilities:

- Synthetic workload generation.
- Trace ingestion.
- Trace normalization.
- Workload replay.
- SimKube integration.
- Kube-burner integration where appropriate.
- Dataset adapters.
- Reproducible experiment inputs.
- Workload lifecycle simulation.

#### Agent F — Networking and Distributed Systems Engineer

Responsibilities:

- Real container-based workloads.
- Network experiment profiles.
- Microservice call graphs.
- Traffic generation.
- Network latency and bandwidth experiments.
- Fault injection.
- Evaluation of Containerlab and Chaos Mesh.

#### Agent G — Python SDK and Developer Experience Engineer

Responsibilities:

- Python package architecture.
- Typed public API.
- CLI.
- Configuration validation.
- Environment catalog interface.
- Error handling.
- Developer ergonomics.
- Documentation and examples.

#### Agent H — Observability and Experiment Data Engineer

Responsibilities:

- Metrics collection.
- Kubernetes event collection.
- Experiment artifacts.
- Result schemas.
- Benchmark comparisons.
- Prometheus integration where appropriate.
- Statistical correctness.
- Distinguishing simulated results from actual measurements.

#### Agent I — QA and Independent Verification Engineer

Responsibilities:

- Develop acceptance tests independently from implementation.
- Perform black-box testing.
- Execute real integration scenarios.
- Test failure modes.
- Test cleanup.
- Test reproducibility.
- Verify documented commands.
- Challenge implementation claims.

This agent must not simply accept implementation-agent reports as evidence.

#### Agent J — Security, Dependency, and Licensing Reviewer

Responsibilities:

- Dependency provenance.
- Open-source license compliance.
- Secret handling.
- Kubernetes context isolation.
- Privileged container requirements.
- Supply-chain risks.
- Destructive operation safety.
- Review of third-party code reuse.

#### Agent K — Independent Senior Engineering Reviewer

Responsibilities:

- Identify architectural flaws.
- Identify unnecessary abstractions.
- Review maintainability.
- Review integration quality.
- Identify unsupported claims.
- Identify hidden coupling.
- Identify missing tests.
- Identify incomplete product requirements.

This agent should approach the codebase as an external reviewer rather than as its author.

---

## 6. Autonomous Engineering Workflow

Organize development into iterative phases.

### Phase 0 — Environment inspection

Inspect the available development environment.

Determine:

- Operating system.
- CPU architecture.
- Available CPU and memory.
- Available disk space.
- Container runtime availability.
- Docker-compatible API availability.
- Kubernetes-related tools.
- Python version.
- Network access.
- Git availability.
- Agent orchestration capabilities.
- Existing repository contents.
- Existing Kubernetes contexts.

Preserve existing user files and repositories.

If the working directory is empty, initialize an appropriate project structure.

Do not modify unrelated repositories or Kubernetes clusters.

### Phase 1 — Research

Investigate the projects listed later in this specification.

Produce:

- A dependency evaluation matrix.
- A build-versus-reuse matrix.
- A compatibility assessment.
- A licensing assessment.
- A list of architectural references.
- A list of candidate implementation references.
- A list of rejected alternatives and reasons for rejection.

Store research results in the repository.

### Phase 2 — Architecture and contracts

Define:

- System architecture.
- Package boundaries.
- Catalog schema.
- Environment profile schema.
- Infrastructure backend contracts.
- Component adapter contracts.
- Workload source contracts.
- Scenario execution contracts.
- Metrics collection contracts.
- Experiment result schema.
- Lifecycle and cleanup semantics.

Create architecture decision records for important decisions.

Have an independent reviewer challenge the architecture before extensive implementation.

Resolve review findings autonomously.

### Phase 3 — Vertical slice

Build the smallest complete end-to-end workflow.

It must:

1. Create or start a local environment.
2. Install or configure required components.
3. Verify readiness.
4. Generate or replay a workload.
5. Execute an experiment.
6. Collect actual observations.
7. Persist results.
8. Reset or clean up resources.

Do not build an extensive plugin system before validating this workflow.

### Phase 4 — Parallel implementation

Assign independent agents to clearly defined components.

Use isolated branches or worktrees to prevent conflicting modifications.

Establish interface contracts before parallel implementation.

Avoid assigning multiple agents uncontrolled write access to the same files.

Integrate completed components incrementally.

### Phase 5 — Independent verification

Verification agents must execute the software.

They must validate behavior rather than merely inspect the implementation.

Whenever possible, test from a fresh checkout or clean environment.

### Phase 6 — Review and remediation

Perform independent reviews.

Create a structured issue list with:

- Severity.
- Description.
- Reproduction procedure.
- Evidence.
- Expected behavior.
- Actual behavior.

Assign remediation to implementation agents.

Have independent reviewers verify the fixes.

Repeat until critical and high-severity issues are resolved or explicitly documented as environmental blockers.

### Phase 7 — Final product validation

Run all available acceptance tests.

Validate installation instructions, examples, CLI commands, Python API examples, and supported environment profiles.

Generate the final engineering report.

Do not request human review between phases.

Do not stop after completing documentation if implementation or validation remains unfinished.

---

## 7. Technology Landscape and Reuse Strategy

The following projects have been identified as potentially valuable building blocks or implementation references.

Treat the classification below as an initial engineering recommendation, not as proof that every integration is viable.

Investigate each relevant project before committing to a dependency.

For every evaluated project, record its final classification as one of:

- Runtime dependency.
- Optional integration.
- Development or testing dependency.
- Reusable implementation source.
- Architectural reference.
- Experimental data source.
- Deferred candidate.
- Rejected candidate.

A project may have multiple classifications.

Do not integrate every project simply because it appears in this specification.

---

## 8. Category A — Primary Infrastructure Components to Reuse Directly

These projects should generally be integrated rather than reimplemented.

### 8.1 Kind

Repository:

https://github.com/kubernetes-sigs/kind

Documentation:

https://kind.sigs.k8s.io/

Intended use:

- Real local Kubernetes control planes.
- Real Kubernetes worker nodes.
- Real container execution.
- Operator development.
- Controller development.
- Networking experiments.
- Integration testing.

Implement a Kind backend or an appropriate adapter around existing lifecycle management functionality.

Support configurable:

- Kubernetes versions.
- Node counts.
- Node roles.
- Node labels.
- Node taints.
- Networking.
- Resource limits where supported.
- Local registry configuration when required.

Do not reimplement Kind cluster provisioning.

### 8.2 KWOK — Kubernetes WithOut Kubelet

Repository:

https://github.com/kubernetes-sigs/kwok

Documentation:

https://kwok.sigs.k8s.io/

Intended use:

- Large-scale simulated Kubernetes nodes.
- Scheduling experiments.
- Control-plane experiments.
- Resource topology simulation.
- Virtual GPU nodes.
- Pod lifecycle simulation.
- Scaling experiments.

Investigate both:

- Standalone KWOK clusters.
- KWOK integration into a real Kubernetes control plane.

Provide a reusable abstraction over KWOK node and pod lifecycle configuration.

Investigate whether a reusable Python interface can simplify interaction with KWOK.

Do not imply that KWOK executes real workloads or produces real application network traffic.

### 8.3 Kubernetes Python Client

Repository:

https://github.com/kubernetes-client/python

Use the official Kubernetes Python client where appropriate.

Do not implement a custom Kubernetes API client unless a compelling technical reason exists.

### 8.4 Helm

Repository:

https://github.com/helm/helm

Use existing upstream Helm charts for infrastructure components whenever suitable.

The platform should manage:

- Version pinning.
- Installation.
- Upgrade where necessary.
- Values configuration.
- Readiness verification.
- Cleanup.

Hide routine Helm operations from users without preventing inspection of effective values.

### 8.5 kubectl

Use the official Kubernetes tooling where it simplifies lifecycle management and diagnostics.

Avoid unnecessary shell parsing when a stable typed API is available.

---

## 9. Category B — Scheduling Systems to Integrate

### 9.1 Default Kubernetes Scheduler

Provide a baseline integration.

Repository:

https://github.com/kubernetes/kubernetes

Support experiments involving:

- Resource requests.
- Node affinity.
- Taints and tolerations.
- Pod affinity and anti-affinity.
- Priority.
- Placement.
- Scheduling latency.

### 9.2 Volcano

Repository:

https://github.com/volcano-sh/volcano

Documentation:

https://volcano.sh/

Use upstream installation mechanisms.

Support representative experiments involving:

- Batch scheduling.
- Queues.
- Gang scheduling.
- Resource allocation.
- Job admission and placement.
- GPU workloads where feasible.

### 9.3 Kueue

Repository:

https://github.com/kubernetes-sigs/kueue

Documentation:

https://kueue.sigs.k8s.io/

Use upstream installation mechanisms.

Support representative experiments involving:

- ClusterQueue.
- LocalQueue.
- ResourceFlavor.
- Workload admission.
- Quotas.
- Queue waiting time.
- Workload priority.
- Cohorts and resource borrowing where supported.

Important:

Kueue is primarily a workload admission and queue management system. It is not equivalent to a replacement Kubernetes pod scheduler.

Do not implement an architecture that incorrectly treats Kueue, Volcano, and the default Kubernetes Scheduler as interchangeable implementations of identical semantics.

Model a scheduling stack as potentially containing:

- A workload admission controller.
- A queue manager.
- A pod scheduler.
- Batch job controllers.
- Resource allocation mechanisms.

Provide normalized experiment inputs where meaningful while preserving system-specific semantics.

### 9.4 NVIDIA KAI Scheduler

Repository:

https://github.com/NVIDIA/KAI-Scheduler

Evaluate as an optional integration.

Focus on GPU-oriented experiments.

Implement only after the baseline scheduling integrations are functioning.

### 9.5 Custom scheduling systems

Provide an extension mechanism allowing users to introduce:

- Custom schedulers.
- Scheduler plugins.
- Scheduling controllers.
- Custom workload admission systems.
- Experimental scheduling stacks.

A user should not need to modify the framework core to introduce a new scheduling system.

---

## 10. Category C — Workload Generation and Trace Replay Components

### 10.1 SimKube

Repository:

https://github.com/acrlabs/simkube

Documentation:

https://simkube.dev/

This is a high-priority investigation target.

SimKube provides a Kubernetes record-and-replay simulation environment based on KWOK.

Investigate:

- Trace recording.
- Trace format.
- Replay mechanisms.
- Cluster simulation lifecycle.
- Pod lifecycle behavior.
- Simulation configuration.
- Scaling scenarios.
- Existing workload traces.
- Metrics and observability.

Prefer using SimKube as an existing runtime component where appropriate rather than implementing an equivalent replay engine.

Investigate its operational requirements and compatibility with the proposed cluster backends.

Respect the project's license and contribution policies, including its restrictions on AI-generated upstream contributions.

Do not submit AI-generated contributions upstream.

### 10.2 Kube-burner

Repository:

https://github.com/kube-burner/kube-burner

Documentation:

https://kube-burner.github.io/kube-burner/

Intended use:

- Kubernetes API workload generation.
- Large-scale object creation.
- Resource churn.
- Benchmark scenarios.
- Metrics collection.

Evaluate as an optional workload generation backend.

### 10.3 ClusterLoader2

Repository:

https://github.com/kubernetes/perf-tests/tree/master/clusterloader2

Intended use:

- Kubernetes scalability tests.
- Configurable workload scenarios.
- Performance measurements.
- Reusable benchmark definitions.

Evaluate whether direct integration is beneficial.

If integration introduces unnecessary complexity, use it as a design and implementation reference.

Do not integrate both ClusterLoader2 and Kube-burner merely to provide duplicated functionality.

### 10.4 Native synthetic workload generation

Implement missing workload generation functionality where existing tools are unsuitable.

Support:

- Fixed arrival schedules.
- Seeded random arrivals.
- Burst workloads.
- Configurable job duration.
- CPU and memory requests.
- GPU requests.
- Priority distributions.
- Job sizes.
- Multiple workload classes.
- Heterogeneous resource demand.

Consider appropriate existing Python scientific and statistical libraries.

Do not create a new general-purpose discrete-event simulation engine unless the research demonstrates a genuine requirement.

---

## 11. Category D — Developer Workflow and Testing Components

### 11.1 Testcontainers

Repositories:

https://github.com/testcontainers/testcontainers-python

https://github.com/testcontainers/testcontainers-java

Documentation:

https://testcontainers.com/

https://testcontainers-python.readthedocs.io/

This project is both a major architectural reference and a potential development dependency.

Study:

- Lifecycle abstraction.
- Context managers.
- Resource cleanup.
- Readiness strategies.
- Reusable service modules.
- Developer-facing API ergonomics.
- Composition of infrastructure dependencies.
- Test framework integration.

Evaluate the existing K3s support in Testcontainers Python.

Use Testcontainers directly where it simplifies dependency provisioning or integration testing.

Do not force the entire KubeREP architecture into the Testcontainers lifecycle model if long-lived experimental environments require different semantics.

The conceptual inspiration is:

Testcontainers for application dependencies.

KubeREP for reusable Kubernetes infrastructure research environments.

### 11.2 ctlptl

Repository:

https://github.com/tilt-dev/ctlptl

Investigate direct reuse for:

- Declarative local cluster management.
- Local container registries.
- Cluster lifecycle configuration.

Use it if it materially reduces the amount of custom infrastructure lifecycle code.

### 11.3 Tilt

Repository:

https://github.com/tilt-dev/tilt

Documentation:

https://tilt.dev/

Evaluate as an optional development integration for:

- Local operator development.
- Controller development.
- Automatic image rebuilding.
- Incremental deployments.
- Developer feedback loops.

### 11.4 Skaffold

Repository:

https://github.com/GoogleContainerTools/skaffold

Evaluate as an alternative to Tilt.

Avoid making both mandatory dependencies.

### 11.5 Chainsaw

Repository:

https://github.com/kyverno/chainsaw

Documentation:

https://kyverno.github.io/chainsaw/

Evaluate for:

- Declarative end-to-end tests.
- Operator validation.
- Controller reconciliation tests.
- Kubernetes resource assertions.
- Integration acceptance testing.

Prefer using existing Kubernetes testing capabilities rather than creating a new general-purpose test DSL.

### 11.6 Kubernetes E2E Framework

Repository:

https://github.com/kubernetes-sigs/e2e-framework

Use where appropriate for Go-based Kubernetes integration tests.

Evaluate whether it should remain an optional testing integration.

### 11.7 Envtest

Documentation:

https://book.kubebuilder.io/reference/envtest.html

Relevant repository:

https://github.com/kubernetes-sigs/controller-runtime

Investigate as a lightweight backend or testing integration for controller development.

Explicitly account for the absence of normal Kubernetes controllers and kubelets in basic envtest environments.

### 11.8 Podsmith

Package:

https://pypi.org/project/podsmith/

Investigate its actual implementation, maintenance status, API, and licensing.

Evaluate its approach to programmable Kubernetes test environments.

Potential classification:

- Architectural reference.
- Reusable implementation source.
- Optional dependency if justified.

### 11.9 pytest-kubernetes

Package:

https://pypi.org/project/pytest-kubernetes/

Evaluate for Python test lifecycle integration.

Prefer lightweight pytest fixtures and existing functionality over developing another generic Python testing framework.

---

## 12. Category E — Networking and Fault Injection

### 12.1 Chaos Mesh

Repository:

https://github.com/chaos-mesh/chaos-mesh

Documentation:

https://chaos-mesh.org/

Evaluate direct integration for:

- Network latency.
- Packet loss.
- Bandwidth-related experiments where supported.
- Pod failures.
- Container failures.
- Other controlled infrastructure failures.

Validate container runtime requirements, privileges, and macOS-hosted Linux compatibility.

Only perform fault injection inside explicitly owned experimental environments.

### 12.2 Containerlab

Repository:

https://github.com/srl-labs/containerlab

Documentation:

https://containerlab.dev/

Evaluate for:

- Declarative network topologies.
- Network devices.
- Network research.
- Multi-cluster networking.
- Integration with Kind.

Treat Containerlab as optional.

Do not make complex network infrastructure a prerequisite for simple operator or scheduler experiments.

### 12.3 iDynamics

Repository:

https://github.com/Cloudslab/iDynamics

This is a high-priority research and implementation reference for real microservice experiments.

Study:

- Service graph definitions.
- Call graph generation.
- Configurable microservices.
- Traffic generation.
- Network latency and bandwidth.
- Topology configuration.
- Metrics collection.
- Repeatable experiment execution.

Determine whether suitable modules can be integrated directly.

If the project is not suitable as a runtime dependency, reuse compatible implementation patterns or implement narrowly scoped alternatives.

Do not unnecessarily reproduce the entire research framework.

### 12.4 Network traffic generators

Investigate suitable existing tools such as:

- k6.
- Fortio.
- Locust.
- iperf3.

Select tools based on the required traffic model.

Distinguish:

- Application request workloads.
- Microservice call graphs.
- Network throughput tests.
- Kubernetes object event workloads.

These are different experimental domains and must not be conflated.

---

## 13. Category F — Research Projects and Implementation References

The following projects should primarily be studied for architecture, reusable implementation, experiment methodology, and design.

Do not automatically add them as runtime dependencies.

### 13.1 K8s GPU Scheduler Benchmark

Repository:

https://github.com/sunilmehta-si/k8s-gpu-scheduler-benchmark

Study:

- Integration of Kind and KWOK.
- Virtual GPU topologies.
- Scheduler stack switching.
- Volcano integration.
- Kueue integration.
- KAI integration.
- Workload normalization.
- Trace replay.
- Benchmark metrics.
- Comparison methodology.
- Cluster configuration.
- Experiment orchestration.

This is a high-priority implementation reference.

Determine whether particular modules can be reused legally and technically.

Avoid copying the entire benchmark architecture if it conflicts with the broader product vision.

### 13.2 K8s GPU Scheduler Lab

Repository:

https://github.com/Zhanyl-tech/k8s-gpu-scheduler-lab

Study:

- Reproducible scheduler comparisons.
- Heterogeneous GPU fleets.
- Resource fragmentation.
- Virtual GPU node topology.
- Real Kubernetes control-plane experiments.

Verify which advertised scheduling integrations actually exist and function.

### 13.3 NVIDIA KNavigator

Repository:

https://github.com/NVIDIA/knavigator

Benchmark resources:

https://github.com/NVIDIA/knavigator/tree/main/resources/benchmarks

Study:

- Benchmark workflow definitions.
- Virtual node configuration.
- GPU workload scenarios.
- Gang scheduling.
- Scheduler scaling experiments.
- Topology-aware experiments.
- Scheduler-specific configuration.
- Result collection.

Consider reusing validated scenarios where licenses and interfaces permit.

### 13.4 Kubernetes Scheduler Simulator

Repository:

https://github.com/kubernetes-sigs/kube-scheduler-simulator

Study:

- Scheduler plugin visibility.
- Cluster state import.
- Snapshot handling.
- Scheduling decision inspection.
- Experimental configuration.
- User experience.

Evaluate an optional integration.

Do not make its web interface a required component of the initial product.

### 13.5 Kubernetes Scheduler Library

Repository candidate:

https://github.com/kubernetes-sigs/scheduler-library

Verify the repository, current project status, and actual APIs before relying on it.

Investigate:

- In-memory cluster representations.
- Scheduling simulations.
- What-if analysis.
- Placement evaluation.
- Snapshot-based experiments.

Treat it as an optional future backend or design reference rather than a mandatory dependency.

### 13.6 CODECO Experimentation Framework — CODEF

Repository candidate:

https://gitlab.eclipse.org/eclipse-research-labs/codeco-project/experimentation-framework-and-demonstrations/experimentation-framework

Study:

- Declarative experiment definitions.
- Infrastructure abstraction.
- Experiment orchestration.
- Cloud-edge experiments.
- Data collection.
- Reproducibility.
- Scenario definitions.

Determine whether relevant components can be extracted or reused.

Avoid inheriting unnecessary assumptions about remote infrastructure.

### 13.7 IBM ADO

Repository:

https://github.com/IBM/ado

Study:

- Experiment spaces.
- Benchmark orchestration.
- Parameter exploration.
- Experiment metadata.
- Result management.
- Repeatable scientific workflows.

Consider its design for experiment execution and future parameter sweeps.

Do not introduce a complex experimental database or optimization framework unless required.

### 13.8 EnOSlib

Repository:

https://github.com/BeyondTheClouds/enoslib

Study:

- Infrastructure provider abstractions.
- Experiment lifecycle.
- Resource roles.
- Infrastructure-independent experiment descriptions.
- Separation of deployment and experimentation.

### 13.9 Kiso

Documentation candidate:

https://kiso.readthedocs.io/en/latest/

Verify the project's identity and capabilities.

Investigate reusable experiment lifecycle concepts if relevant.

---

## 14. Category G — Experimental Data Sources

Implement a trace catalog and a pluggable ingestion interface.

### Google Cluster Data / Borg Traces

https://github.com/google/cluster-data

Potential use:

- Workload arrivals.
- Resource demand.
- Task duration.
- Cluster scheduling patterns.

### Alibaba Cluster Data

https://github.com/alibaba/clusterdata

Potential use:

- Batch workloads.
- GPU workloads.
- CPU and memory demand.
- Resource topology.
- Production scheduling patterns.

### Alibaba Microservice Traces

https://github.com/alibaba/clusterdata/tree/master/cluster-trace-microservices-v2022

Potential use:

- Microservice interaction graphs.
- Call patterns.
- Application traffic modeling.
- Network experiment inputs.

### Microsoft Azure Public Dataset

https://github.com/Azure/AzurePublicDataset

Potential use:

- VM workload patterns.
- Resource demand.
- Serverless invocation patterns.
- Workload arrival distributions.

### SimKube public traces

https://simkube.dev/

Investigate available replayable Kubernetes traces.

### Trace handling requirements

Do not download entire multi-gigabyte or multi-terabyte datasets by default.

Provide:

- Small bundled synthetic fixtures.
- Small licensed real-data samples where redistribution is permitted.
- On-demand dataset downloading.
- Local caching.
- Checksum verification.
- Dataset provenance.
- Version information.
- Licensing information.
- Documented normalization procedures.

Distinguish raw traces from transformed experimental workload definitions.

Never silently invent missing trace fields.

Document assumptions used when converting historical production traces into experimental workloads.

---

## 15. Build-Versus-Reuse Requirements

The research agent must create a matrix containing:

- Project name.
- Repository URL.
- Project purpose.
- Relevant functionality.
- License.
- Maintenance status.
- Supported platforms.
- ARM64 compatibility.
- Integration requirements.
- Runtime dependencies.
- Reusable modules.
- Limitations.
- Decision.
- Decision rationale.

Follow this rule:

If an existing tool already performs a task reliably, prefer integrating it.

If a project contains useful implementation but is unsuitable as a dependency, evaluate legally compatible reuse of the relevant implementation.

If a project offers good architecture but unsuitable implementation, use it as a design reference.

If no existing project solves the requirement adequately, implement the missing functionality.

Do not copy third-party code without checking its license.

Preserve applicable copyright notices and attribution.

Maintain a THIRD_PARTY_NOTICES file when required.

Pin upstream versions or commit references for reproducibility.

Do not assume that a publicly accessible repository is freely reusable.

---

## 16. Main Product: Environment Profile Catalog

The environment profile catalog is the central product abstraction.

Do not treat it as a secondary collection of examples.

An environment profile should represent a reusable, validated experimental infrastructure configuration.

Each profile should define:

- Profile identifier.
- Human-readable description.
- Intended experimental use.
- Infrastructure backend.
- Kubernetes version constraints.
- Cluster topology.
- Node templates.
- Required infrastructure components.
- Optional infrastructure components.
- Default configurations.
- Supported workload sources.
- Supported experiment scenarios.
- Metrics collection capabilities.
- Resource requirements.
- Platform compatibility.
- Readiness checks.
- Functional validation.
- Cleanup strategy.
- Reset strategy.
- Known limitations.
- Evidence of validation.

Profiles should support configuration overrides without requiring users to duplicate the entire profile.

Provide configuration validation before infrastructure provisioning begins.

Use a versioned profile schema.

### Required initial catalog

#### Profile 1: operator-dev

Purpose:

Local development and testing of Kubernetes operators.

Potential components:

- Kind.
- Local container registry where necessary.
- Deployment workflow.
- CRD installation.
- Controller logging.
- Resource assertions.
- Chainsaw or equivalent testing.

Demonstrate an operator or controller reconciling an actual Kubernetes resource.

#### Profile 2: controller-dev

Purpose:

Testing custom Kubernetes controllers.

Support:

- Watching Kubernetes resources.
- Reconciliation.
- Resource mutation.
- Error handling.
- Restart behavior.
- Custom controller deployment.

Allow shared implementation with operator-dev.

Do not artificially duplicate infrastructure.

#### Profile 3: scheduler-large-scale

Purpose:

Large-scale control-plane and scheduling experiments.

Potential components:

- KWOK.
- Kubernetes Scheduler.
- Configurable virtual nodes.
- Synthetic workloads.
- Scheduling metrics.
- Kubernetes events.

Support configurable cluster sizes with safe local resource defaults.

#### Profile 4: batch-scheduling

Purpose:

Batch workload admission and placement experiments.

Potential components:

- Kind and/or KWOK.
- Volcano.
- Kueue.
- Default Kubernetes Scheduler.
- Queue configuration.
- Batch workloads.
- Scheduling stack adapters.

Support switching scheduling stacks without requiring the user to recreate infrastructure configuration manually.

#### Profile 5: gpu-scheduling

Purpose:

GPU scheduling experiments without physical GPUs.

Potential components:

- KWOK.
- Virtual GPU resources.
- Heterogeneous node pools.
- GPU workload generators.
- Volcano.
- Kueue.
- Optional KAI.

Explicitly distinguish simulated GPU capacity from actual GPU execution.

#### Profile 6: autoscaling-research

Purpose:

Testing Kubernetes autoscaling components.

Potential components:

- Kind and/or KWOK.
- SimKube.
- Workload replay.
- Synthetic scaling demand.
- Metrics sources.
- Autoscaler integration where feasible.

Avoid claiming resource utilization or autoscaling realism beyond the capabilities of the selected backend.

#### Profile 7: network-research

Purpose:

Experimentation with real container networking and distributed system components.

Potential components:

- Kind.
- Real workloads.
- Traffic generation.
- Configurable microservice topology.
- Optional Chaos Mesh.
- Optional Containerlab.

This profile must use real data-plane workloads where actual network behavior is being measured.

#### Profile 8: resilience-testing

Purpose:

Testing infrastructure behavior under controlled failure conditions.

Potential components:

- Kind.
- Real workloads.
- Fault injection.
- Kubernetes events.
- Recovery measurements.
- Observability.

Provide deterministic fault scenarios where reasonably possible.

### Catalog prioritization

The entire catalog represents the product target.

Implement profiles incrementally.

Mandatory first release profiles:

1. operator-dev.
2. scheduler-large-scale.
3. batch-scheduling.
4. gpu-scheduling.
5. A basic network-research profile.

Then implement autoscaling-research, controller-dev, and resilience-testing as resources and validated dependencies permit.

Do not advertise a profile as ready unless it has passed its required validation.

Catalog entries may have explicit statuses:

- Validated.
- Partially validated.
- Experimental.
- Planned.
- Blocked.

A planned profile is not a delivered feature.

---

## 17. Infrastructure Backend Abstraction

Design a small, explicit infrastructure backend interface.

Potential backends:

- KindBackend.
- KwokBackend.
- HybridKindKwokBackend.
- ExistingClusterBackend.
- Optional EnvtestBackend.
- Optional K3sBackend.

Investigate whether existing projects can supply parts of this abstraction.

The backend contract should cover appropriate operations such as:

- Capability detection.
- Provisioning.
- Starting.
- Stopping.
- Readiness verification.
- Kubernetes client access.
- Topology configuration.
- Diagnostic collection.
- Reset.
- Destruction.

Not every backend must support every operation.

Use explicit capability declarations.

Examples of capabilities:

- Real container execution.
- Virtual nodes.
- Virtual GPU resources.
- Network fault injection.
- Real network measurements.
- Metrics availability.
- Pod lifecycle simulation.
- Control-plane testing.

Reject invalid combinations early.

For example, a workload requiring actual TCP communication must not be silently executed in a KWOK-only environment.

---

## 18. Node and Resource Topology Catalog

Provide reusable topology definitions.

Examples:

- Single-node development cluster.
- Three-node development cluster.
- Homogeneous CPU cluster.
- Heterogeneous CPU and memory cluster.
- Large virtual node fleet.
- GPU node fleet.
- Heterogeneous GPU fleet.
- Multi-zone topology.
- Tainted batch nodes.
- Mixed workload cluster.

A topology definition should support where appropriate:

- Node pools.
- Node counts.
- CPU capacity.
- Memory capacity.
- Extended resources.
- GPU counts.
- Labels.
- Taints.
- Zone labels.
- Affinity-related metadata.
- Allocatable resources.
- Configurable simulated lifecycle behavior.

Do not confuse requested resources, allocatable resources, observed utilization, and simulated utilization.

Support NVIDIA Fake GPU Operator or other existing GPU simulation tooling as an optional research candidate.

Investigate whether it complements KWOK for specific scenarios.

Never require actual NVIDIA hardware for the standard GPU scheduling profile.

Document which GPU behaviors are genuinely modeled and which are only represented as Kubernetes resource metadata.

---

## 19. Infrastructure Component Catalog

Provide an independently reusable component catalog.

Potential component identifiers:

- default-scheduler.
- volcano.
- kueue.
- kai-scheduler.
- simkube.
- prometheus.
- kube-burner.
- chaos-mesh.
- local-registry.
- traffic-generator.

Each component entry should include:

- Upstream source.
- Version.
- Installation mechanism.
- Configuration schema.
- Compatibility constraints.
- Dependencies.
- Conflicts.
- Readiness checks.
- Functional checks.
- Removal procedure.

Allow users to compose compatible components.

Validate incompatible combinations.

Do not rely solely on Helm installation success to determine readiness.

A successfully created deployment is not proof of a functioning component.

---

## 20. Scheduler Stack Switching

This feature is especially important.

Provide a declarative mechanism for selecting a scheduling stack.

Users should be able to perform comparable experiments across:

- Default Kubernetes Scheduler.
- Volcano.
- Kueue with Kubernetes Scheduler.
- Other supported scheduling stacks.

The user should not need to manually recreate all infrastructure manifests.

Investigate two switching strategies.

### Strategy A: In-place switching

Reuse the same experimental cluster while:

- Removing or isolating previous stack components.
- Installing the requested stack.
- Cleaning relevant workloads and resources.
- Validating the new stack.
- Preventing previous experimental state from contaminating results.

### Strategy B: Reproducible clean environments

Recreate or restore an equivalent cluster automatically from the same validated profile when isolation requires it.

Prioritize reproducibility and correctness over unconditional in-place switching.

Do not guarantee that all scheduling systems can be safely switched within the same live cluster.

Record the strategy used in experiment metadata.

For comparative experiments, ensure:

- Equivalent topology.
- Equivalent workload inputs where meaningful.
- Equivalent workload arrival schedule.
- Consistent resource requests.
- Controlled initialization.
- Consistent metric definitions.
- Clear documentation of stack-specific differences.

---

## 21. Workload Model

Develop a canonical workload representation that can be adapted to different experimental backends and scheduling systems.

Potential workload fields:

- Workload identifier.
- Arrival time.
- Workload class.
- Replica count.
- CPU request.
- Memory request.
- Extended resource requests.
- GPU request.
- Expected duration.
- Priority.
- Queue.
- Placement constraints.
- Dependencies.
- Service graph reference.
- Traffic pattern reference.

Not every workload field applies to every backend.

Adapters must preserve relevant semantics.

For example:

- A Volcano batch job may represent gang scheduling requirements.
- A Kueue workload may require admission before pod scheduling.
- A default scheduler experiment may operate on ordinary Kubernetes Jobs or Pods.

Do not make comparisons misleading by silently discarding important scheduling semantics.

Separate the following concepts:

1. Kubernetes API object workload.
2. Batch job arrival workload.
3. Simulated compute workload.
4. Actual container compute workload.
5. Actual application network traffic.
6. Historical trace-derived workload.

Implement explicit adapters between these concepts where appropriate.

---

## 22. Scenario Catalog

An experiment scenario should be reusable independently of an environment profile.

Examples:

### Scheduler scenarios

- Homogeneous batch jobs.
- Burst arrivals.
- Mixed job sizes.
- Priority competition.
- Queue contention.
- Gang scheduling.
- GPU fragmentation.
- Heterogeneous GPU placement.
- Resource exhaustion.
- Preemption where supported.

### Controller scenarios

- Create custom resource.
- Reconcile dependent resources.
- Modify desired state.
- Delete custom resource.
- Recover after controller restart.
- Recover from reconciliation failure.

### Network scenarios

- Client-server requests.
- Microservice call graph.
- Cross-node communication.
- Configurable request rate.
- Network latency injection.
- Packet loss.
- Service failure and recovery.

### Scalability scenarios

- Increasing node counts.
- Increasing workload arrival rate.
- Increasing concurrent workloads.
- Kubernetes object churn.
- Control-plane response under load.

Each scenario must declare:

- Required backend capabilities.
- Required components.
- Input parameters.
- Execution procedure.
- Expected observations.
- Completion conditions.
- Timeout.
- Metrics.
- Cleanup procedure.

Provide small, deterministic smoke-test variants of expensive scenarios.

---

## 23. Experiment Configuration

Provide a versioned declarative configuration format.

The following is illustrative. Refine it through architecture review.

```yaml
apiVersion: kuberep.dev/v1alpha1
kind: Experiment

metadata:
  name: gpu-scheduling-comparison

environment:
  profile: gpu-scheduling
  backend: hybrid-kind-kwok

topology:
  profile: heterogeneous-gpu
  parameters:
    small_nodes: 4
    large_nodes: 2

scheduling:
  stack: volcano

workload:
  source: synthetic
  scenario: mixed-gpu-jobs
  parameters:
    jobs: 20
    arrival_pattern: burst
    seed: 42

execution:
  timeout: 300
  reset_before_run: true

observability:
  collectors:
    - kubernetes-events
    - scheduling-metrics

artifacts:
  directory: ./results
```

Provide:

- Typed validation.
- Clear validation errors.
- Configuration defaults.
- Configuration overrides.
- Effective configuration export.
- Schema versioning.
- JSON Schema where practical.

Do not require users to understand internal Helm values for common experiments.

---

## 24. Python SDK

Python should be the primary programmable user-facing API.

The API must support interactive development, scripts, automated tests, and research notebooks.

Illustrative usage:

```python
from kuberep import Lab

with Lab(profile="gpu-scheduling") as lab:
    lab.use_scheduling_stack("volcano")

    result = lab.run(
        scenario="mixed-gpu-jobs",
        seed=42,
        parameters={"jobs": 20},
    )

    print(result.summary())
```

Illustrative comparative experiment:

```python
from kuberep import Lab

with Lab(profile="batch-scheduling") as lab:
    results = lab.compare(
        stacks=["default", "volcano", "kueue"],
        scenario="batch-burst",
        seed=42,
    )

    results.export("./results")
```

Illustrative operator development:

```python
from kuberep import Lab

with Lab(profile="operator-dev") as lab:
    lab.deploy("./my-operator")

    result = lab.run(
        scenario="controller-reconciliation",
    )

    result.assert_success()
```

These examples describe the desired developer experience. They are not mandatory exact implementation signatures.

Design and implement the final API consistently.

Requirements:

- Type annotations.
- Context manager support.
- Explicit lifecycle management for persistent labs.
- Structured exceptions.
- Capability inspection.
- Access to underlying Kubernetes clients.
- Configuration overrides.
- Result objects.
- Reasonable logging.
- Predictable cleanup behavior.

Do not return fabricated success objects when underlying commands fail.

---

## 25. CLI

Implement a simple, discoverable CLI.

Illustrative commands:

```bash
kuberep doctor

kuberep catalog list
kuberep catalog show gpu-scheduling
kuberep catalog validate

kuberep up operator-dev
kuberep deploy ./my-operator
kuberep test
kuberep status
kuberep logs
kuberep down
```

Scheduling workflow:

```bash
kuberep up gpu-scheduling

kuberep stack select volcano
kuberep run --scenario mixed-gpu-jobs --seed 42

kuberep reset

kuberep stack select kueue
kuberep run --scenario mixed-gpu-jobs --seed 42
```

Comparative execution:

```bash
kuberep compare \
  --profile gpu-scheduling \
  --stacks volcano,kueue,default \
  --scenario mixed-gpu-jobs \
  --seed 42
```

Configuration-driven execution:

```bash
kuberep run experiment.yaml
```

Trace management:

```bash
kuberep traces list
kuberep traces inspect alibaba-gpu
kuberep traces fetch alibaba-gpu
```

These are target interface examples.

Prioritize a coherent, implemented interface over reproducing every proposed command verbatim.

Requirements:

- Helpful command discovery.
- Actionable error messages.
- Nonzero exit codes on failure.
- Machine-readable output where useful.
- Local diagnostics.
- Dry-run or effective-configuration inspection where feasible.
- Explicit environment selection.
- No accidental modification of unrelated clusters.

---

## 26. Lifecycle and State Management

Support both:

### Ephemeral environments

Automatically created and cleaned up for tests or isolated experiments.

### Persistent experimental environments

Reusable across development iterations.

The user should be able to:

- Start an environment once.
- Deploy different components.
- Execute multiple experiments.
- Reset experiment-specific state.
- Stop the environment.
- Resume where supported.
- Destroy it explicitly.

Define ownership and cleanup boundaries.

Differentiate:

- Experiment cleanup.
- Workload cleanup.
- Component removal.
- Profile reset.
- Complete cluster destruction.

Label or otherwise track resources owned by KubeREP.

Never delete unrelated Kubernetes resources.

Use isolated kubeconfig files or explicitly scoped contexts.

Do not automatically operate against the user's default Kubernetes context.

Implement safeguards against accidental execution on production clusters.

---

## 27. Observability and Metrics

Prefer existing observability tools.

Evaluate:

- Kubernetes events.
- Kubernetes API status.
- Prometheus.
- OpenTelemetry.
- Component-native metrics.
- Kube-burner measurements.

Do not make a full observability stack mandatory for lightweight experiments.

Implement a metrics collector abstraction that permits lightweight and advanced collectors.

### Scheduling metrics

Where observable and semantically meaningful:

- Workload arrival time.
- Admission time.
- Queue waiting time.
- Pod scheduling time.
- Scheduling latency.
- Job completion time.
- Pending workload count.
- Resource allocation.
- Placement distribution.
- GPU fragmentation.
- Throughput.
- Fairness.
- Preemption events.

### Controller metrics

- Reconciliation latency.
- Reconciliation count.
- Failure count.
- Recovery time.
- Desired-state convergence.
- Resource creation and deletion observations.

### Network metrics

- Request rate.
- Successful requests.
- Errors.
- Latency distributions.
- p50, p95, and p99 latency.
- Actual throughput.
- Recovery after failure.

### Critical metric correctness requirements

Never report simulated resource requests as measured CPU or GPU utilization.

Never report successful synthetic pod lifecycle transitions as successful execution of real compute workloads.

Never compare incompatible metric definitions without explicit explanation.

Distinguish:

- Measured values.
- Derived values.
- Simulated values.
- Estimated values.
- Unavailable values.

Record provenance for important metrics.

---

## 28. Experiment Artifacts and Results

Each experiment should produce a structured artifact directory.

Illustrative structure:

```text
results/
  experiment-id/
    manifest.yaml
    effective-config.yaml
    environment.json
    dependency-versions.json
    topology.yaml
    workload.jsonl
    events.jsonl
    metrics.json
    metrics.csv
    summary.json
    logs/
    diagnostics/
    report.md
```

Adapt the format where technically justified.

Requirements:

- Machine-readable results.
- Human-readable summary.
- Recorded experiment inputs.
- Raw observations where feasible.
- Structured metrics.
- Error details.
- Validation status.
- Version and provenance information.

Provide simple comparison output for multiple experiments.

Do not prioritize dashboard development over correctness of experimental data.

A complex web interface is not required for the initial release.

---

## 29. Repository Architecture

Use a conventional, maintainable Python project structure.

An illustrative structure:

```text
kuberep/
  pyproject.toml
  README.md
  LICENSE
  THIRD_PARTY_NOTICES.md

  src/
    kuberep/
      api/
      cli/
      config/
      catalog/
      backends/
      components/
      topology/
      scheduling/
      workloads/
      traces/
      scenarios/
      observability/
      experiments/
      lifecycle/
      results/
      diagnostics/

  catalog/
    profiles/
    components/
    topologies/
    scenarios/
    traces/

  examples/
    operator/
    controller/
    scheduling/
    gpu/
    networking/

  tests/
    unit/
    contract/
    integration/
    e2e/
    acceptance/
    fixtures/

  docs/
    architecture/
    adr/
    research/
    profiles/
    development/
    troubleshooting/

  .claude/
    agents/

  .github/
    workflows/
```

This structure is illustrative.

The architecture agent may simplify or reorganize it.

Do not create empty modules merely to match the suggested directory structure.

Only introduce abstractions that have concrete users.

---

## 30. Implementation Quality Requirements

Prefer:

- Modern supported Python versions.
- Type annotations.
- Small, cohesive modules.
- Explicit dependency boundaries.
- Structured configuration.
- Well-defined public interfaces.
- Deterministic test fixtures.
- Clear errors.
- Standard packaging conventions.

Evaluate suitable tools such as:

- Pydantic.
- Typer or Click.
- pytest.
- Ruff.
- mypy or equivalent.
- uv or another suitable package management workflow.

Avoid overengineering.

Do not introduce distributed infrastructure management services, message buses, databases, or a large plugin framework without a demonstrated need.

Use a plugin interface only where actual extension requirements justify it.

The initial product should be understandable and maintainable by a single experienced engineer.

---

## 31. Testing Strategy

Implement a comprehensive layered testing strategy.

### Unit tests

Test:

- Configuration parsing.
- Schema validation.
- Capability matching.
- Catalog resolution.
- Workload transformations.
- Trace parsing.
- Metric calculations.
- Error handling.
- State transitions.

### Contract tests

Test:

- Infrastructure backend behavior.
- Component adapters.
- Scheduling stack adapters.
- Workload generators.
- Scenario interfaces.
- Metrics collector interfaces.

### Integration tests

Test with actual supported tools:

- Kind.
- KWOK.
- Kubernetes API.
- Volcano.
- Kueue.
- Relevant workload generators.
- Actual container execution.
- Relevant networking components.

### End-to-end tests

Execute user-facing workflows from the CLI and Python SDK.

### Independent black-box acceptance tests

The QA agent must develop acceptance tests from the product specification rather than merely reproduce implementation behavior.

Where feasible, the acceptance tests should be written before the corresponding implementation is complete.

Mocks are acceptable for isolated unit tests.

Mocks are not acceptable as the sole evidence that infrastructure integration works.

---

## 32. Mandatory Acceptance Scenarios

### Acceptance A — Fresh installation

From a clean checkout:

1. Install the Python package.
2. Run environment diagnostics.
3. List catalog profiles.
4. Inspect a profile.
5. Validate an experiment configuration.

The documented instructions must work.

### Acceptance B — Operator development

1. Start a real local Kubernetes environment.
2. Deploy an example operator or controller.
3. Create a resource requiring reconciliation.
4. Observe the actual reconciliation outcome.
5. Modify the resource.
6. Observe convergence.
7. Collect diagnostics.
8. Clean up.

### Acceptance C — Large virtual cluster

1. Start a KWOK-based environment.
2. Create a configurable virtual node topology.
3. Submit a workload.
4. Observe real scheduling decisions through Kubernetes API state.
5. Collect scheduling-related metrics.
6. Clean up.

### Acceptance D — Scheduling stack comparison

1. Select an equivalent experimental topology.
2. Execute a seeded workload against the default scheduler.
3. Execute an appropriately normalized workload against Volcano.
4. Execute an appropriately normalized workload against Kueue.
5. Collect results.
6. Produce a comparison.
7. Explain relevant semantic differences.

Do not require the systems to produce identical outcomes.

Verify that the inputs and metrics are sufficiently comparable for the stated experimental objective.

### Acceptance E — Virtual GPU experiment

1. Create heterogeneous virtual GPU nodes.
2. Submit GPU-requesting workloads.
3. Observe scheduling and pending workloads.
4. Collect placement and allocation data.
5. Report fragmentation or related metrics where valid.

No physical GPU should be required.

### Acceptance F — Real networking experiment

1. Start a real container-capable environment.
2. Deploy at least two communicating components.
3. Generate actual application requests.
4. Measure actual request success and latency.
5. Collect observations.
6. Clean up.

Fault injection may be added as an independently validated extension.

### Acceptance G — Workload replay

1. Load a small trace or trace-derived fixture.
2. Validate its schema.
3. Replay its workload arrival sequence.
4. Record the effective replay inputs.
5. Repeat the experiment with the same seed and configuration.
6. Verify input reproducibility.

### Acceptance H — Failure handling

Test:

- Invalid configuration.
- Missing prerequisites.
- Unsupported platform.
- Unavailable container runtime.
- Failed component installation.
- Failed readiness checks.
- Experiment timeout.
- Interrupted experiment.
- Cleanup after partial failure.

### Acceptance I — Environment safety

Verify that:

- KubeREP uses explicitly owned resources.
- Cleanup does not delete unrelated resources.
- Default production contexts are not modified.
- Failed experiments do not leave uncontrolled infrastructure running.
- Destructive operations are correctly scoped.

### Acceptance J — User experience

An independent agent should attempt the following using only the README:

- Install KubeREP.
- Start a profile.
- Run an experiment.
- Inspect results.
- Reset the environment.
- Shut down the environment.

Record friction points and improve the product accordingly.

---

## 33. Independent Review Protocol

Implementation agents are not the final authority on the correctness of their own work.

For each major component:

1. The implementation agent reports completed functionality.
2. An independent agent examines the implementation.
3. The verification agent runs relevant tests.
4. The reviewer identifies problems.
5. The implementation agent fixes them.
6. The verification agent retests.
7. The technical lead records the final status.

Require evidence.

Acceptable evidence includes:

- Actual command output.
- Actual Kubernetes resource state.
- Test results.
- Logs.
- Metrics.
- Generated experiment artifacts.
- Reproduction steps.

The following are not sufficient evidence:

- Code exists.
- A manifest was generated.
- A Helm chart was rendered.
- An agent claims the feature works.
- The README describes the feature.
- Unit tests using mocks pass.
- The expected command looks syntactically correct.

Use adversarial review.

Reviewers should actively attempt to falsify implementation claims.

Test edge cases and failure conditions.

If a feature has not been executed, mark it as unvalidated.

Do not lower acceptance criteria merely to make the project appear complete.

---

## 34. Autonomous Decision-Making

Do not ask the human user to choose:

- Package structure.
- Programming libraries.
- CLI libraries.
- Internal API naming.
- Configuration representation.
- Dependency management.
- Testing frameworks.
- Component adapter implementation details.
- Reasonable default settings.
- Architecture trade-offs.

Make these decisions independently.

Record significant decisions and their rationale.

If agents disagree:

1. Compare alternatives against the product requirements.
2. Run a small experiment where practical.
3. Review maintenance and integration costs.
4. Select the simplest sufficiently capable solution.
5. Record the decision.

If a requirement is ambiguous, choose the most reasonable interpretation that preserves the product vision.

If an environmental prerequisite is missing, attempt a safe and appropriate resolution within the authorized development environment.

If it cannot be resolved, document the blocker and continue with other work.

Do not treat a missing optional integration as a reason to abandon the entire project.

Do not bypass permission controls, security boundaries, or required authorization.

Do not provision paid cloud resources.

Do not install unrelated system-wide software without appropriate authorization.

Do not upload source code, credentials, experiment data, or local files to external services without authorization.

---

## 35. Resource Management

The project must be usable on a developer workstation.

Before expensive experiments:

- Inspect available CPU.
- Inspect available memory.
- Inspect available disk space.
- Determine container runtime resource limits.

Use conservative default experiment sizes.

Provide larger scenarios as explicit configuration options.

Avoid uncontrolled resource consumption.

Use:

- Timeouts.
- Bounded concurrency.
- Bounded workload sizes.
- Cleanup on failure.
- Process lifecycle management.
- Explicit termination conditions.

Do not launch expensive GPU fleet simulations merely because the simulator permits them.

The default smoke tests should be small enough to execute routinely.

Document actual measured resource requirements rather than inventing them.

---

## 36. Documentation Requirements

Produce documentation for actual implemented functionality.

Required documentation:

### README

Include:

- Problem statement.
- Product vision.
- Quick start.
- Prerequisites.
- Installation.
- Supported profiles.
- Basic CLI examples.
- Basic Python examples.
- Current limitations.

### Architecture documentation

Include:

- System boundaries.
- Component responsibilities.
- Infrastructure backend architecture.
- Catalog architecture.
- Experiment lifecycle.
- Data flow.
- Extension points.
- Simulation versus real execution.

### Profile documentation

Each implemented profile should include:

- Purpose.
- Components.
- Configuration.
- Resource requirements.
- Supported scenarios.
- Example commands.
- Metrics.
- Validation status.
- Known limitations.

### Extension documentation

Explain how to add:

- An environment profile.
- An infrastructure backend.
- A component adapter.
- A scheduling stack.
- A workload source.
- A trace adapter.
- A scenario.
- A metrics collector.

### Troubleshooting documentation

Cover realistic failures encountered during development and validation.

### Research documentation

Include the evaluated open-source landscape and build-versus-reuse decisions.

Do not generate excessive generic documentation.

Prefer concrete examples derived from executed experiments.

---

## 37. Examples and Demonstrations

Include working examples for:

1. Developing a minimal Kubernetes operator.
2. Testing a controller.
3. Running a scheduling experiment.
4. Comparing scheduling stacks.
5. Running a virtual GPU scheduling experiment.
6. Replaying a workload trace.
7. Running a real network communication experiment.

Use minimal illustrative research components.

Do not spend substantial effort developing sophisticated example applications.

The examples exist to demonstrate the platform.

Provide runnable configurations and documented execution commands.

Where feasible, retain small representative result artifacts generated by actual executions.

---

## 38. CI and Automated Validation

Create an appropriate continuous integration configuration.

Separate:

- Fast unit tests.
- Static analysis.
- Configuration validation.
- Contract tests.
- Infrastructure integration tests.
- End-to-end tests.

Avoid requiring every expensive infrastructure experiment to execute on every change.

Provide reproducible local commands equivalent to CI steps.

Pin dependency versions where practical.

Validate third-party tool availability.

Test cross-platform behavior where actual runners are available.

Do not claim successful macOS ARM64 testing if tests were executed only on Linux AMD64.

Explicitly identify tested and untested platforms.

---

## 39. Engineering Progress and Agent Traceability

Because this project is also an experiment in autonomous multi-agent development, maintain a concise engineering record.

Create files such as:

```text
docs/engineering/
  development-plan.md
  agent-assignments.md
  decision-log.md
  review-findings.md
  validation-evidence.md
  implementation-status.md
  final-report.md
```

Record:

- Actual agents used.
- Agent responsibilities.
- Tasks assigned.
- Tasks completed.
- Architectural decisions.
- Disagreements and resolutions.
- Review findings.
- Defects discovered by independent agents.
- Defects fixed.
- Tests executed.
- Failed integration attempts.
- Dependencies selected.
- Dependencies rejected.
- Human interventions, if any.
- Environmental blockers.

If reliable cost, elapsed time, or token usage information is available, record it.

Do not invent agent activity, usage statistics, execution durations, or review outcomes.

Persist the task and implementation state sufficiently for the project to be resumed if context or session limits interrupt execution.

---

## 40. Suggested Implementation Milestones

### Milestone 1 — Product foundation

- Python package.
- CLI.
- Configuration validation.
- Profile catalog.
- Kind backend.
- KWOK backend.
- Environment lifecycle.
- Basic diagnostics.
- Working smoke tests.

### Milestone 2 — Operator and controller development

- operator-dev profile.
- Example controller.
- Deployment workflow.
- Reconciliation validation.
- Persistent environment lifecycle.

### Milestone 3 — Scheduling experimentation

- scheduler-large-scale profile.
- Default scheduler integration.
- Volcano integration.
- Kueue integration.
- Scheduling stack abstraction.
- Synthetic workloads.
- Scheduling result collection.

### Milestone 4 — Virtual GPU experiments

- Heterogeneous virtual GPU topology.
- GPU workload scenarios.
- GPU scheduling comparisons.
- Allocation and fragmentation observations.

### Milestone 5 — Trace-driven experiments

- Trace catalog.
- Trace ingestion.
- Trace normalization.
- Small replayable fixtures.
- SimKube integration where suitable.
- Reproducibility validation.

### Milestone 6 — Networking experiments

- network-research profile.
- Real microservice communication.
- Traffic generation.
- Actual latency measurements.
- Optional controlled network degradation.

### Milestone 7 — Additional profiles and extensibility

- Autoscaling research.
- Resilience testing.
- Additional scheduling systems.
- Additional workload generators.
- Validated extension interfaces.

### Milestone 8 — Product hardening

- Independent architecture review.
- Independent code review.
- Security and licensing review.
- Black-box acceptance testing.
- Documentation verification.
- Remediation.
- Final engineering report.

Adjust milestone sequencing where dependencies require it.

Do not treat completion of an early milestone as permission to stop.

Continue toward the full product target within the available execution environment and resource limits.

---

## 41. Anti-Patterns to Avoid

Do not produce:

- An impressive architecture diagram with little functioning code.
- A catalog containing mostly unimplemented profiles.
- Hundreds of generated manifests without validation.
- A universal abstraction hiding fundamentally different scheduler semantics.
- A framework that requires more configuration than the tools it wraps.
- A system that depends on paid cloud infrastructure.
- A large dependency graph with duplicated functionality.
- A collection of hardcoded shell scripts disguised as a framework.
- A test suite that mocks every meaningful integration.
- Synthetic metrics presented as actual measurements.
- Documentation describing features that do not exist.
- A complex web interface before core functionality works.
- Premature distributed architecture.
- Speculative scalability claims.
- Unvalidated cross-platform compatibility claims.
- Unsafe cluster cleanup.
- Unlicensed copying of third-party implementation.

Most importantly, do not recreate the original problem by constructing a platform whose own setup and maintenance require excessive cognitive overhead.

---

## 42. Definition of Done

A feature is complete only when:

1. Its implementation exists.
2. Its configuration is validated.
3. It integrates with the relevant real infrastructure.
4. It has meaningful automated tests.
5. Its expected behavior has been observed.
6. Its failure modes are handled.
7. Its cleanup behavior is verified.
8. Its documentation matches its implementation.
9. An independent reviewer has evaluated it where possible.
10. Identified critical and high-severity defects have been resolved or explicitly documented as blockers.

The product is considered successfully delivered when an engineer can use the implemented catalog to perform meaningful Kubernetes experiments without manually assembling the underlying infrastructure for each experiment.

Do not redefine success as merely generating source code.

---

## 43. Final Engineering Report

At the end, produce a detailed report containing:

### Delivered functionality

List the actual implemented and validated capabilities.

### Environment catalog

For each profile, report:

- Implementation status.
- Validation status.
- Components.
- Supported scenarios.
- Tested platform.
- Known limitations.

### Dependency and reuse report

Describe:

- Directly integrated open-source projects.
- Reused implementation.
- Architectural references.
- Rejected dependencies.
- Newly implemented functionality.
- Reasons for original implementation.

### Validation report

Include:

- Test commands.
- Actual results.
- Acceptance scenarios executed.
- Integration results.
- Experiment artifacts.
- Failed tests.
- Unvalidated functionality.

### Independent review report

Include:

- Agents used.
- Review methodology.
- Defects discovered.
- Defects corrected.
- Remaining findings.
- Limitations of agent independence.

### Autonomous engineering assessment

Evaluate the experiment itself.

Answer:

- How much of the engineering lifecycle was performed autonomously?
- Which tasks benefited from parallel agents?
- Which defects were discovered by independent reviewers?
- Which architectural decisions required revision?
- Which dependencies reduced implementation effort?
- Which dependencies introduced unexpected complexity?
- Where did autonomy fail?
- Was human intervention required?
- What remains unvalidated?

### Product limitations

Explicitly identify incomplete features, environmental blockers, unsupported platforms, and known technical debt.

Do not conceal unfinished work.

### Quick start

Provide verified commands allowing the user to begin using the delivered product.

---

## 44. Final Execution Instruction

Begin now.

Inspect the environment.

Create the engineering team.

Research the existing projects.

Establish the product architecture.

Create independent implementation and verification workstreams.

Implement the actual software.

Integrate existing tools instead of unnecessarily recreating them.

Write original code for missing abstractions and functionality.

Execute real experiments.

Collect evidence.

Review the implementation independently.

Fix discovered defects.

Repeat validation.

Deliver the working repository and the final engineering report.

Do not stop at planning.

Do not wait for human architectural approval.

Do not request routine implementation confirmations.

Do not present unexecuted code as a validated product.

When resource or environment limitations prevent completion of a requirement, document the limitation truthfully and continue with the remaining work.

The ultimate objective is to create a durable engineering foundation that allows researchers and infrastructure engineers to spend their time investigating Kubernetes behavior rather than repeatedly constructing experimental infrastructure.

Build the laboratory in which future research will happen.