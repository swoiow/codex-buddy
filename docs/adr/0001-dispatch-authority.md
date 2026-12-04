# ADR-0001 — Single Durable Dispatch Authority

Status: Accepted

## Context

Hook continuations, App Server turns, scheduled jobs and team workflows
can target the same execution resource. Separate in-memory dispatch
engines would obscure ownership and could duplicate work after a failure.

## Decision

Use the SQLite Jobs ledger as the only dispatch authority. Static and
dynamic teams submit the same dependency graph. Thread provisioning owns
allocation, not job dispatch. Separate runtime completion from independent
acceptance; do not automatically replay ambiguous external effects.

## Consequences

State and acceptance survive process restart, but uncertainty may require
human reconciliation. Thread allocation and evidence projection remain
independent modules rather than alternate orchestration engines.

Current behavior: [Workflow Contract](../contracts/WORKFLOW-CONTRACT.md).
