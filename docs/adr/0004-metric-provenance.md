# ADR 0004: Client-side watch timing and explicit metric provenance

Status: accepted

Context: creationTimestamp/lastTransitionTime have 1 s resolution; KWOK completions are simulated;
GPU numbers on virtual nodes are allocations, not utilization.

Decision: a pod watch records first-observed times for created/bound/running/finished (ms
resolution, includes watch delivery delay). Every `Metric` carries provenance and source. GPU
allocation and fragmentation are computed from 1 s snapshots of bound-and-unfinished pods and
labelled `derived`. Simulated completion metrics are labelled `simulated`.
