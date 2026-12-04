# ADR 0006: Opt-in extra CA for kind nodes (TLS-intercepting proxies)

Status: accepted

Context: on networks with TLS interception, containerd inside kind nodes cannot pull images
(x509: unknown authority). This was hit during development.

Decision: `KUBEREP_EXTRA_CA_FILE=<pem>` makes the kind/hybrid backend copy the CA into every node,
run `update-ca-certificates` and restart containerd before anything is installed. The host's
container runtime VM must trust the CA too (documented in troubleshooting). Off by default.
