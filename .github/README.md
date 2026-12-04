# Verification workflows

CI follows Bee-ASGI's source, strict unit, browser verification, wheel and required
gate pattern, but uses GitHub-hosted runners because Codex Buddy is public.
Main/tag pushes, PRs and manual dispatch validate without private secrets.
The public unit job deliberately excludes the real Bee smoke test, and does
not claim full installed-package dependency verification. The wheel job only
builds and validates distribution metadata. The web job builds the frontend
and exercises Chromium against controlled HTTP/WS fixtures; live runtime
acceptance remains separate. Ruff policy is the supplied
configuration with known-first-party changed to codex_buddy; py313 is the
lint target, Python 3.14 is the runtime requirement.

Ruff maintenance follows Bee-ASGI: dispatch manually with a target branch,
or push a ruff-* tag (encode '/' as '__'). Safe lint fixes and formatting are
committed and pushed to the target branch without force; remaining lint
violations fail the job. Ordinary CI remains read-only. A push made with the
workflow's GITHUB_TOKEN does not start another push CI automatically; dispatch
CI on the resulting branch to verify the new HEAD.

Bee integration is a separate main-only manual workflow. Configure the
protected GitHub environment bee-integration with a read-only, authorized
package index secret BEE_PIP_INDEX_URL that serves the real Bee-ASGI wheel
and required dependencies. Restrict environment deployment to main and use
required reviewers where supported. Never publish private source, credentials,
or integration artifacts to the public repository. Do not use a private
self-hosted runner for untrusted public pull requests.

Public CI passing is not equivalent to a stable v0.5.0 release. The real
Bee integration and [live acceptance procedures](../tests/README.md) remain
separate acceptance requirements. Record actual results and commit/run references in Plan-X.
