# GitHub Actions

## Workflows

| Workflow                                                                                       | Capability                                   | Trigger                                                                        |
| ---------------------------------------------------------------------------------------------- | -------------------------------------------- | ------------------------------------------------------------------------------ |
| [Ruff](https://github.com/swoiow/codex-buddy/actions/workflows/ruff.yml)                       | Automatic lint fixes, formatting and commits | Manual / `ruff-*` tag / trusted PR label `ruff-format`                         |
| [CI](https://github.com/swoiow/codex-buddy/actions/workflows/ci.yml)                           | Build, lint and testing                      | Push to `main`, `v*` tags, PR / Manual                                         |
| [Bee Integration](https://github.com/swoiow/codex-buddy/actions/workflows/bee-integration.yml) | Automated integration testing with Bee-ASGI  | Manual on `main` or the authorized development branch; scoped workflow changes |

## Automation for AI Agents

GitHub Actions workflows are shared execution capabilities available to both human developers and AI agents.

AI agents with authorized GitHub access may invoke these workflows as part of their development tasks, using the triggers supported by their connector:

- **Ruff:** Automatically fix and format source code.
- **CI:** Execute the continuous integration pipeline.
- **Bee Integration:** Execute integration tests against the actual Bee-ASGI runtime.

Prefer existing workflows over reproducing their execution logic or provisioning additional execution environments.

Workflows can be invoked through GitHub Actions, GitHub CLI, GitHub API, or compatible MCP tools. A connector without workflow dispatch or tag creation should use the Ruff PR label rather than edit workflow files or reproduce the formatter.

AI agents should inspect workflow results, retrieve any generated commits, and address remaining actionable failures before continuing development.

## Ruff — Automatic Code Maintenance

[Ruff workflow](https://github.com/swoiow/codex-buddy/actions/workflows/ruff.yml)

Human developers and AI agents may invoke this workflow to apply safe lint fixes and format Python source code directly on a target branch.

No local Ruff installation is required.

### Pull request label (preferred for AI agents)

Add the `ruff-format` label to an open PR from a development branch in this repository. The requester must have repository write, maintain or admin permission; fork PRs and the default branch are excluded. Draft PRs are supported. The workflow formats the PR head at the labeled revision, not the base or synthetic merge commit. If the branch moves before processing or pushing, request formatting again on the latest head.

```bash
gh pr edit <pr-number> --add-label ruff-format
```

An authorized GitHub connector can add the same label without CLI access. If the repository does not yet have the label, create it once in GitHub's repository Labels page (or use `gh label create ruff-format`). Wait for the run to finish before reapplying the label. The workflow removes an accepted request's label at the end, including when formatting or CI dispatch fails; rejected requests may need manual label removal. Inspect the run and refresh the PR head before continuing.

### GitHub Actions

1. Open the Ruff workflow.
2. Select **Run workflow**.
3. Specify the target branch in the `branch` input.
4. Run the workflow.

### GitHub CLI

Format the main branch:

```bash
gh workflow run ruff.yml --ref main -f branch=main
```

Format a development branch:

```bash
gh workflow run ruff.yml --ref main -f branch=feat/example
```

### Git Tags

Push a `ruff-<branch>` tag:

```bash
git tag ruff-main
git push origin ruff-main
```

Encode `/` as `__` for branch names containing slashes:

```bash
git tag ruff-feat__example
git push origin ruff-feat__example
```

### Behavior

- Apply safe lint fixes.
- Format Python source code.
- Commit and push changes to the target branch when necessary.
- Report remaining lint violations requiring manual or agent intervention.
- When changes were pushed and Ruff verification passes, use the existing open PR's CI; dispatch CI explicitly only for a branch without an open same-repository PR. No-op formatting does not dispatch extra CI.

The workflow does not force-push changes. Branch protection rules remain applicable. Python 3.14 is the execution baseline; `ruff.toml` deliberately retains its `py313` target. For public and private repositories, both the remote branch check and push use the job-scoped `GITHUB_TOKEN` without persisting credentials in the self-hosted workspace. The job needs `contents: write`; repository or organization policy must permit the update. No new PAT or private package credentials are needed.

## CI — Continuous Integration

[CI workflow](https://github.com/swoiow/codex-buddy/actions/workflows/ci.yml)

CI runs automatically on pull requests, pushes to `main`, and `v*` tags.

Human developers and AI agents may also invoke CI on demand:

```bash
gh workflow run ci.yml --ref main
```

To run CI against a development branch containing the workflow definition:

```bash
gh workflow run ci.yml --ref feat/example
```

Commits generated by the Ruff workflow using `GITHUB_TOKEN` do not trigger ordinary push-based CI. An open pull request can receive a `synchronize` run, which GitHub may require a repository writer to approve. Ruff queries open same-repository PRs for its target branch after a successful formatting push: when one exists, PR CI owns verification and Ruff does not dispatch a duplicate. Inspect the PR checks and approve the generated run if required. Only branches without an open PR (including main when applicable) receive an explicit `ci.yml` dispatch using Actions write permission. No-op formatting leaves existing CI evidence unchanged. If a run is missing or fails, inspect the final head before manually dispatching CI. Bee Integration remains a separate authorized workflow.

CI does not modify source code or publish packages.

## Bee Integration — Automated Integration Testing

[Bee Integration workflow](https://github.com/swoiow/codex-buddy/actions/workflows/bee-integration.yml)

Human developers and AI agents may directly invoke this workflow to execute integration tests against the actual Bee-ASGI runtime.

```bash
gh workflow run bee-integration.yml --ref main
```

No local Bee-ASGI installation is required.

The protected `bee-integration` environment controls which branches may access private integration resources. The workflow accepts manual dispatch on an authorized branch or a push that changes its own definition; it never runs on pull request or tag events.

Configure `GH_BEE_ASGI_URI` as a **repository secret** containing the canonical GitHub HTTPS repository URL. The repository identity is derived from this secret and masked before requesting a short-lived repository-read grant through the OIDC broker. Configure `ZHI_BROKER_URL`, and, when required by policy, `ZHI_PROJECT_ID` and `ZHI_BROKER_AUDIENCE`; `BROKER_USER_AGENT` is optional. Do not publish private repository names, URLs, refs or credentials in the workflow or documentation.

The source is cloned into an isolated temporary directory and imported directly via `PYTHONPATH`. Only public dependencies and the Buddy wheel are installed with pip. The cloned framework must satisfy Buddy's declared dependency range; optionally set `GH_BEE_ASGI_REF` as a repository secret to select a compatible revision. The Git credential is scoped to the clone/fetch subprocess; the private checkout and job-local virtual environment are removed at completion. The full Python and browser integration suites exercise the real source and installed Buddy package.

## Workflow Results

Inspect workflow runs using GitHub Actions or GitHub CLI:

```bash
gh run list --workflow ruff.yml
gh run list --workflow ci.yml
gh run list --workflow bee-integration.yml
```

Inspect a specific run:

```bash
gh run view <run-id>
```

Retrieve failure logs:

```bash
gh run view <run-id> --log-failed
```

## References

- [GitHub Actions](https://github.com/swoiow/codex-buddy/actions)
- [Workflow definitions](workflows/)
- [Local and runtime testing](../tests/README.md)

Workflow definitions are the authoritative source for execution parameters, dependencies, triggers and permissions.
