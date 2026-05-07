# ADR-0003: AKS authentication via AAD Workload Identity

- **Status**: Accepted
- **Date**: 2026-05-06
- **Deciders**: gpadidala

## Context

The forecaster runs on AKS as the primary deployment target. It needs to
authenticate to Mimir / Azure Monitor managed Prometheus to read metrics.
Three options were on the table:

1. **AAD Pod Identity** — the historical Microsoft pattern using a
   `MicrosoftIdentity` CRD and a per-node MIC controller.
2. **AAD Workload Identity** — the OIDC-federation-based replacement using
   projected service-account tokens.
3. **Static client secrets** in a Kubernetes Secret.

## Decision

Use **AAD Workload Identity** exclusively. Never AAD Pod Identity.

This is HC-3 in the project spec, so this ADR documents the rationale
rather than presenting it as a live tradeoff.

## Why

### Pod Identity is deprecated and removed-in-progress

Microsoft deprecated AAD Pod Identity in October 2022 (with planned
removal). New AKS clusters cannot enable it cleanly; existing clusters
should migrate. Any new system depending on it inherits the deprecation
clock.

### Workload Identity is the modern, OIDC-standard pattern

- Uses OIDC token federation between AKS's OIDC issuer and Azure AD —
  the same pattern GKE (Workload Identity Federation) and EKS (IRSA)
  use. Code reuse across clouds.
- Per-pod credentials via projected service-account tokens. No per-node
  controller, no shared MIC blast radius.
- Cleanly composable with External Secrets Operator (the bound managed
  identity can fetch from Azure Key Vault → ESO writes K8s Secrets →
  Deployment `envFrom` lifts them).

### Static secrets are inadmissible

- Secret rotation becomes manual.
- Compliance (SOC2 / ISO27001) auditors flag long-lived credentials.
- We are committed to "no secrets in the repo" (HC-15). Static client
  secrets force them into ExternalSecrets anyway, but with an extra
  layer of indirection compared to Workload Identity.

## Consequences

**Positive**:

- Same identity pattern across AKS / GKE / EKS — operators learn one
  conceptual model. The Helm chart's `cloud.workloadIdentity.*` knobs
  parameterise the per-cloud annotation differences.
- Token rotation is automatic and short-lived (1h projected tokens).
- Audit trail is in Azure AD, not scattered across K8s Secret resources.

**Negative**:

- Cluster operators must enable the OIDC issuer + Workload Identity
  feature on the AKS cluster (`--enable-oidc-issuer
  --enable-workload-identity`). This is a one-time per-cluster setup
  but needs to be documented.
- The federated identity registration (the
  `az identity federated-credential create` command in
  `OPERATIONS.md`) requires Azure AD permissions some platform teams
  don't have. We document the role binding needed.

## How it manifests in the chart

```yaml
# values-aks.yaml (default)
cloud:
  provider: aks
  workloadIdentity:
    enabled: true       # → SA gets azure.workload.identity/client-id annotation
                        # → Pod template gets azure.workload.identity/use="true" label
    clientId: ""        # injected at install time

# Forbidden by chart guard
serviceAccount:
  annotations:
    aadpodidbinding: ""  # never set this
```

The `serviceaccount.yaml` template only ever sets
`azure.workload.identity/client-id`. There is no path through the chart
that produces an `aadpodidbinding` label.
