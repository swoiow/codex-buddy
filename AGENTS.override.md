# Codex Buddy Engineering Policy

Preserve existing Codex execution semantics in observer mode. Do not bypass sandbox, approvals or authentication. Keep runtime notifications separate from verified business completion. Use one dispatch owner per session, durable claims and no blind retries after ambiguous delivery. Use Bee-ASGI native lifecycle. No private source, credentials, captured transcripts or local database files in Git. Test every state transition. Document unverified integration behavior rather than claiming production readiness.

## Design and ownership

Prefer cohesive modules, explicit names, pure functions for stateless
operations, and small stateful objects only for actual state or resource
ownership. Preserve the existing baseline and extend it incrementally.
Keep one task ledger and one dispatch owner per session. Do not introduce
a competing scheduler or generic RPC forwarding API. Use native Bee-ASGI
lifespan and services.

Do not nest functions without a concrete lexical-lifetime or callback requirement.
Prefer named module functions or methods on a real state/resource owner; do not
replace closures with a generic framework. Business functions and methods must
state their parameter and return contracts and carry domain objects through
callers, not merely annotate an unstructured dictionary. Mandatory dependencies
use normal module imports; optional adapters must have an actual product need.

Place business contracts in `domain/`, repositories and connection ownership
in `storage/`, application orchestration in `services/`, native runtime
adapters in `runtime/`, and hook entry points in `hooks/`. Keep the root
package for application assembly, configuration and shared utilities.
Domain modules must not import persistence, services or native runtime adapters.
Persistence repositories own SQL and row restoration. Services own business
decisions and use explicit transaction scopes spanning repositories when necessary.
Do not pass a database connection or raw SQL rows between domain services.
Translate external errors at the relevant adapter/decoder. Only explicitly
classified transient transport failures may trigger reconnect; programming
errors, rejected authority and malformed protocol responses must not become
ordinary retry events. Cleanup may catch and re-raise failures without
reclassifying them.

## Documentation

Assign each subject one owner. The root README is the user entry;
[docs/README.md](docs/README.md) is navigation; versionless
`docs/contracts/*-CONTRACT.md` defines current behavior; `docs/adr/`
records accepted architectural rationale. Maintainer procedures live in
[.github/GH-Action-README.md](.github/GH-Action-README.md) and [tests/README.md](tests/README.md).
Do not put plans, drafts, development reports, CI histories, handoffs, risks
or external research articles into formal documentation. Record them in
Plan-X. Link to the authoritative owner instead of copying its rules.
Check documentation against current code, configuration and tests; validate
relative links. Do not add mechanical CI gates for incidental filenames or
duplicate the existing lint rules.

## Verification

Tests must protect observable business behavior, a functional invariant,
a protocol or security boundary, or a calculation. Delete assertions and
cases that merely restate constants, copy fixed strings, match exception
wording, or snapshot incidental response/display content. Do not retain
such tests for coverage or test counts. Compare computed results with an
independent expectation, and exercise meaningful input/state transitions.
Exact machine-readable values are justified only when they establish
functional behavior (e.g. ownership, routing, protocol decisions,
state transitions or integrity). Verify effects, not incidental internals.

DOM/browser tests must locate controls and regions through stable,
semantic selectors (e.g. `data-testid` and entity IDs). Do not baseline
rendered text, labels, headings, copy, HTML or cosmetic markup. Assert
interaction effects, visibility, availability, selection, counts, form
state, geometry and resulting API requests or persisted state. Do not
introduce mechanical CI gates for selector or assertion syntax.

Use read-only normal CI and the explicit Ruff maintenance workflow.
Report passed, failed, not run or unverified separately. Public unit and
build checks are not live Codex or Bee-ASGI certification. Keep the
runtime acceptance gates in the maintainer procedure and their observed
results in Plan-X; do not publish a stable release until those gates pass.
