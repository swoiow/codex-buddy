# Local Codex configuration builder: AI operator guide

`buddy-config` is an independent local CLI for native Codex Profile V2.
It has no server, database, model invocation, or runtime proxy dependency.
It manages editable source configuration separately from Buddy server settings.

## Operator workflow

This guide is the configuration contract shipped with the CLI. It describes
how to assist a user; it does not grant filesystem, network, or deployment
authority. The short command synopsis remains available with
`buddy-config --help` and per-command `--help`. Run `buddy-config help`
to read this entire guide, even from an installed wheel without a checkout.

1. Establish the user's target CODEX_HOME, operating system, desired profile
   IDs, existing settings, catalog locations, and intended access boundaries.
   Prefer the user's actual local settings over example values; never invent
   provider credentials, model metadata, tool installations, or file paths.
2. Use an existing editable source directory if available. For a new source,
   choose `import` to preserve named native TOML settings, or `init` if
   starting fresh. A custom scaffold can supply the user's reviewed section
   values and profile list. Use a new source directory for init/import.
3. Preserve valid existing user settings and guidance, including unrelated
   native options, providers, MCP servers, permissions, profiles, catalogs,
   and custom instructions. Treat defaults as examples or gap-fillers,
   not replacements for valid settings. Change only what the user requests
   or what is necessary for the target runtime, and explain any necessary
   migration, removal, or behavioral change before applying it. Resolve an
   unknown value from authorized evidence or ask the user if it materially
   affects the configuration. Keep inline credentials and private prompts local.
4. Run build and check, inspect the JSON plan for expected native paths,
   profile selection, included/omitted sections, catalog references, and
   permission changes. For an existing installation, compare the intended
   effective shared and profile configurations with the current settings,
   including policy overrides; review unexpected differences before apply.
   A failed check is not permission to widen access or bypass the builder.
   Correct the source and build a fresh review plan.
5. Apply only after checking the plan and obtaining or retaining the user's
   explicit authorization to install it. Close Codex first. Recheck
   the actual native session on the local device after application; a
   static check alone does not establish live model or sandbox behavior.

For example, on Windows PowerShell:

```powershell
$homePath = if ($env:CODEX_HOME) { $env:CODEX_HOME } else {
    Join-Path $env:USERPROFILE ".codex"
}
# Existing native profile TOMLs; omit this step if an editable source exists.
buddy-config import --home "$homePath" --source .\local-source
# Or, for a fresh setup: buddy-config init --source .\local-source
# Optional: --template-dir PATH selects the user's reviewed scaffold.
# Edit the local source TOMLs before building.
buddy-config build --source .\local-source --home "$homePath" --out .\build\r1
buddy-config check --out .\build\r1
# Inspect the plan and close Codex. Only apply when installation is authorized.
buddy-config apply --out .\build\r1
```

The same commands work in other shells with their native path syntax.
`buddy-config init --help`, `import --help`, `build --help`,
`check --help`, and `apply --help` give each command's arguments.

## Source and rendering

Use `buddy-config init --source local-source` to copy generic examples and
editable template/policy defaults into a new directory. Replace example model,
provider, paths, and MCP settings with real locally authorized values.
`buddy-config import --home CODEX_HOME --source local-source` instead imports
only the named existing native configuration TOMLs into a new directory.
Either command accepts `--template-dir PATH` for a different source scaffold.
Import deliberately removes native instruction/catalog selectors controlled by
the builder. Copy desired custom instruction text into the local source KV.
No auth files, private prompt files, or session history are imported.

`shared.toml` is the single common native `[config]` baseline and also
defines the unprofiled native defaults. Each named `<profile>.toml` provides
only profile-specific overrides and selects a declarative policy. Keep
common values in shared; do not duplicate inherited settings in the editable
profile merely because the generated native file materializes them.
Native tables merge recursively; scalars and arrays replace. The
`codex-config-buddy` namespace is not passed through to Codex.
An overridden MCP server is emitted as a complete effective native server
definition (including its transport); unchanged servers remain inherited.
This allows Codex to validate the writable profile independently during edits.

Example of shared source KV:

```toml
[codex-config-buddy]
profiles = ["gpt", "glm"]
target_platform = "posix"

[codex-config-buddy.agents.md.shared]
title = "AGENTS.md"
engineering = "Choose the working method according to the task and workspace."
```

Profile source example (use real authorized model/provider settings; these
are illustrative only):

```toml
[config]
model = "example-model"
model_provider = "example-provider"
model_reasoning_effort = "medium"
default_permissions = "non-codex-workspace"

[codex-config-buddy]
policy = "third-party"

[codex-config-buddy.agents.md.example]
title = "Example profile"
privacy = "Use only authorized current workspace context."
session_continuity = "Resume only sessions verified for this profile."

[codex-config-buddy.instruction.example]
role = "You are a coding agent."
personality = "Be concise and evidence-driven."
```

Add the chosen profile ID to `shared.toml`'s profiles list, configure its
provider under native `[config.model_providers]`, use real local MCP
transport settings under `[config.mcp_servers]`, and supply its local
catalog reference if required. The example policy requires named permissions,
specific sections and MCP definitions; inspect the actual `policies.toml`
and `templates.toml` in the editable source. Model/provider/effort are
required profile config fields; the builder validates declared rules rather
than guessing missing settings. Keep provider-specific memory/permission
boundaries separate from common engineering guidance.

The order and content of optional sections are set by `templates.toml`,
using only literal `{{ key }}` placeholders. For example:

```toml
[agents.sections.engineering]
heading = "## Engineering methodology"
body = "{{ engineering }}"
```

A section with no nonblank values is omitted, including its heading. Partial
values, unknown data keys, malformed placeholders, or required missing
sections are errors. Values are literal, not recursively evaluated. Add a
new section by modifying layout and KV rather than Python. An absent local
template file uses packaged defaults.

A profile supplies only its own `[codex-config-buddy.agents.md.<key>]` and
`[codex-config-buddy.instruction.<key>]` values. Shared key is `shared`;
profile keys can be literal safe identifiers or the quoted `"${model}"`
placeholder, and must not collide. AGENTS text is distinct from model base
replacement:

- Shared AGENTS renders to native `AGENTS.md`.
- Profile AGENTS renders to `AGENTS.<key>.md`; the same text is embedded
  in native `developer_instructions`.
- A nonempty model base renders to `instructions/<key>.md`, referenced by
  native `model_instructions_file`. An explicitly empty profile instruction
  table retains the native/catalog model base; an absent table inherits
  optional shared base KV, otherwise retains the native base.

Keep common engineering methods, tool responsibilities, and collaboration
rules in shared AGENTS. Use model-base instructions for the role,
personality, reasoning and interaction style that intentionally differs
from the native or catalog prompt. The shared instruction table is an
optional full replacement fallback, not extra text appended to profile
instructions; normally keep it empty if each model has its own base.
Avoid maintaining the same engineering rule in both layers.

Instructions describe how an agent should work; they do not grant, revoke,
or enforce capabilities. Native configuration and the effective policy
overlay determine the configured access, subject to the runtime, host and
any managed restrictions. Describe the current access boundary in guidance
without turning a configurable default into an unconditional instruction.

Native project instructions continue to apply. A nonempty native
`AGENTS.override.md` is rejected rather than silently overwritten.

## MCP tool approvals

Use the MCP server as the default unit of trust and individual tools as
exceptions. Do not require users to approve every tool separately when they
have deliberately authorized a trusted server for routine work. Preserve
existing native approval settings on import; do not replace them with a
blanket policy. Adding a server, enabling its tools, and approving calls
are separate decisions.

In `shared.toml`, add the native key to each existing server table (do not
declare the same TOML table twice). Use a profile's `[config.mcp_servers]`
tables instead when its trust boundary differs. For example, assuming these
servers and tool names have already been configured and verified:

```toml
# Trusted server: allow routine calls without individual Codex tool prompts.
[config.mcp_servers.example-trusted]
default_tools_approval_mode = "approve"

# One sensitive operation on that server still requires approval.
[config.mcp_servers.example-trusted.tools.delete_record]
approval_mode = "prompt"

# Another server: prompt for tools not annotated as read-only.
[config.mcp_servers.example-mixed]
default_tools_approval_mode = "writes"
```

Codex supports these native modes:

- `auto`: retain native automatic approval behavior; not unconditional allow.
- `approve`: allow calls under this tool approval policy without individual
  prompts. Use only for servers or tools the user has explicitly trusted.
- `writes`: ask for approval when a tool is not marked read-only; verify
  that the server's annotations are accurate before relying on them.
- `prompt`: require approval for the tool; reserve for actions needing
  individual review.

An explicit `tools.<tool>.approval_mode` takes precedence over the server's
default. `enabled_tools` and `disabled_tools` control which tools are
exposed, not their approval modes. Never infer unrestricted trust from an
installed server, a tool name, or its annotations alone. Review data access
and execution capabilities, especially for filesystem and shell MCPs and
third-party model profiles; client sandbox rules do not necessarily restrict
a server's own process or remote service.

Keep native `approval_policy` (for example, `"on-request"`) and filesystem
permissions separate from MCP tool approval settings. Do not set
`approval_policy = "never"` or widen the sandbox just to avoid routine MCP
prompts. Server-level approval does not override managed policy, server
authentication, or separate input/authorization requests. Buddy passes
native configuration through; it does not implement an additional
per-tool approval layer or authorize every newly added server.

Reference: [Codex MCP configuration](https://learn.chatgpt.com/docs/extend/mcp).

## Policies, catalog, and target platform

`policies.toml` declares provider mode (`native`, `custom`, or `any`),
catalog mode (`required`, `optional`, or `forbidden`), required section IDs,
required MCP names and a final native configuration overlay. A policy can
also require a named managed permission profile (`permission = "named"`);
legacy `sandbox_mode` or built-in permission presets cannot substitute for
it. Provider policy does not choose the platform filesystem policy; the enforce overlay
rejects platform permission, legacy sandbox, and Windows backend selectors.
Generic defaults demonstrate native memory access and third-party memory
restrictions; these are editable policy choices, not immutable model
behavior. The selected policy's `enforce` overlay is applied after the
profile's native overrides. To intentionally change an enforced setting,
review and edit the selected policy rather than adding a conflicting
profile value or instruction. MCP server availability and native memory
generation are independent settings. Rebuild, check, and review the
effective configuration; native runtime behavior must be verified where
it matters. The builder does not implement a separate access-control system.

Model catalog **references** are independent of base instruction replacement.
A required catalog must exist and contain the selected model exactly once.
The builder reads it and records its digest as an input, then writes the
absolute original path to `model_catalog_json`; the catalog is not a
generated file, is not copied, and is never changed. Optional catalogs are
referenced only when explicitly supplied, forbidden catalogs are rejected.
Use repeatable `--catalog PROFILE=PATH`, or `[catalog] file` relative to source.
Required catalog fallback is `CODEX_HOME/model-catalogs/<profile>.json`.
Keep referenced files at a stable local path; rebuild after changes.
Model metadata remains in that catalog even if model base text is overridden.

Select `target_platform = "windows"` or `"posix"` in the shared Buddy
namespace; when omitted, a native Windows host or explicitly configured
Windows sandbox selects Windows, otherwise POSIX. The preflight validates
both the unprofiled shared default and each profile's effective settings.
Native Windows legacy elevated requires the filesystem root to be readable.
A custom named narrow-read profile lacking a portable symbolic root read
grant cannot pass this check; Buddy does **not** add that grant automatically.
Legacy unelevated also cannot enforce deny-read carveouts and is not a safe
fallback for that use case. Explicit MXC selection skips the elevated-specific
restriction but still depends on actual device capability and policy.
An automatic MXC preference can fall back to legacy elevated.

For Windows elevated, users who intentionally accept broad read access can
declare `":root" = "read"` in the chosen named filesystem profile and review
explicit deny-read paths for private files. Do not use this as a substitute
for workspace-only reads; exact denies protect only specified paths and
glob matches have process-start snapshot limitations. Keep the applicable
AGENTS/configuration readable and validate real native startup and tool
permissions. Use WSL or a separate appropriately restricted environment
for stronger read boundaries. The static check is conservative, not
certification of Windows ACLs, device setup, or sandbox enforcement.

References: [Codex Windows sandbox](https://learn.chatgpt.com/docs/windows/windows-sandbox),
[permissions](https://learn.chatgpt.com/docs/permissions).

### Updating review-candidate sources

Existing v4 local sources may have copied the earlier provider policy's
`enforce.default_permissions`. Move that setting to the profile's native
`[config]`, set the third-party policy's `permission = "named"`, and select
the target platform. Alternatively copy the new default policy template and
review any locally customized policies. Do not automatically add root access.
Create a fresh plan; older review plans are intentionally not accepted.
The existing catalog can remain in place: it is now only a validated reference.

## Review and apply

```sh
buddy-config build --source local-source --home /path/to/codex-home --out build/r1
buddy-config check --out build/r1
# Inspect plan.json. Close Codex before explicit application.
buddy-config apply --out build/r1
```

Build writes only a JSON review plan, including rendered/skipped section IDs,
selected policies, target, original catalog references, native config and
text, and source/target digests. Check recompiles, validates serialization
in memory, and rejects source/target drift. Neither creates native files or
modifies CODEX_HOME. Cross-target plans are review-only; apply requires the
local host target to match the plan. Apply serializes cooperating local
writers with a per-home lock, checks again, backs up changed files, installs
documents before their referring TOMLs, verifies writes and rolls back its
own changes where safe on failure. It does not delete unrelated or obsolete
files. If interrupted, inspect the lock and backup before manual recovery;
multi-file replacement is not an OS transaction and external writers are
not locked out.

Use the existing review, native CLI and platform-specific acceptance process.
No automated semantic conflict or sandbox guarantee is inferred from text
rendering or static checks. Keep private editable sources, model catalogs,
plans, backups, and credentials out of Git. Only generic sample resources
are distributed.
