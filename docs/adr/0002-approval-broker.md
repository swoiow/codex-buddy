# ADR-0002 — Independent Approval Decisions

Status: Accepted

## Context

An App Server request for human approval may arrive while other RPC
responses and notifications are in flight. Awaiting an operator inside
the sole receive loop could block the transport.

## Decision

Separate the Approval Broker from the reader and the job ledger. Bind
operator decisions to the exact connection and request, and retain an
audit record. Do not introduce an unrestricted auto-approval mode.

## Consequences

The reader can continue handling correlated responses during human review.
A disconnected approval must not be automatically reissued; the ledger
distinguishes a decision from delivery. Approval is not job acceptance.

Current behavior: [App Server Contract](../contracts/APP-SERVER-CONTRACT.md).
