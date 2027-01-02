# Codex Buddy Documentation

The [root README](../README.md) is the user entry. These contracts describe
current behavior, not a development plan. Accepted ADRs explain durable
decisions without overriding the contracts.

## Guides

- [Quickstart](quickstart.md)
- [Configuration reference](configuration.md)
- [Native CLI hooks](hooks.md)
- [Slack decision channel](slack.md)

## Current contracts

- [Configuration and observation](contracts/OBSERVATION-CONTRACT.md)
- [Local Codex configuration builder](contracts/CONFIG-BUILDER-CONTRACT.md)
- [App Server and operator controls](contracts/APP-SERVER-CONTRACT.md)
- [Job scheduling and team workflows](contracts/WORKFLOW-CONTRACT.md)
- [External facts](contracts/FACTS-CONTRACT.md)

## Architecture decisions

- [ADR-0001 — Single durable dispatch authority](adr/0001-dispatch-authority.md)
- [ADR-0002 — Independent approval decisions](adr/0002-approval-broker.md)

## Maintainer references

- [Engineering policy](../AGENTS.override.md)
- [CI operations](../.github/GH-Action-README.md)
- [Live acceptance procedures](../tests/README.md)
