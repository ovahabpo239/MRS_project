# ADR-0009: AWS as the only cloud

- **Status:** accepted
- **Date:** 2026-12-13

## Context

[ADR-0004](0004-aws-primary-azure-secondary.md) made AWS the primary cloud and kept Azure as a
second deployment target. The Azure side is no longer deployed. Its subscription is empty: the
permanent layer is gone, including the identity that GitHub Actions logged in with, so the nightly
`infra-azure` run failed every time and hid real failures among the red ones.

## Decision

- **AWS is the only cloud.** The AWS decisions of ADR-0004 still hold: EKS, the split into a
  permanent bootstrap and ephemeral environments, and cloud-neutral layers above Kubernetes.
- **The Azure target is removed:** its Terraform, scripts, CI workflow, spec and README, and the
  `CLOUD` switch of the `make cloud-*` targets.

## Alternatives considered

| Option | Why not (or when we would choose it instead) |
|---|---|
| Bootstrap Azure again and keep both | Every change to the shared design has to be made twice, for a target nobody deploys. |
| Keep the code, delete only the workflow | Terraform that CI no longer checks goes stale, and the docs would still promise a working fallback. |

## Consequences

- Infrastructure changes are made once, and a red infrastructure run means something again.
- There is no second cloud to fall back on if the AWS credit runs out; the local kind cluster is
  what remains.
- The Azure code stays in the Git history (last present in commit `3ad9b98`) if it is needed again.
