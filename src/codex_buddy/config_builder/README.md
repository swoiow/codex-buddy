# Codex configuration builder

A local, declarative configuration compiler. Run `buddy-config help` to
obtain the [AI operator guide and current configuration contract](resources/OPERATOR-GUIDE.md)
from the installed package. `buddy-config --help` provides the concise command
synopsis.

## Existing user configuration

When configuring an existing installation, preserve valid user settings and
effective behavior. Start from the user's existing editable source or import
their native configuration; example templates are not replacement configurations.
Follow the [operator workflow](resources/OPERATOR-GUIDE.md#operator-workflow)
before applying changes.

## Instruction methodology

Use shared AGENTS for common engineering methods and tool responsibilities,
and model-base instructions for the model's role, personality and reasoning
style. Shared model instructions are an optional replacement fallback, not
a second engineering guide. Maintain each rule in one authoritative layer.
Instructions guide behavior; native configuration and the selected policy
define configured access. See the packaged guide for policy precedence
and review.

The linked operator guide is the single source for this methodology, section
KV, profile policies, catalog references, platform compatibility, and the
build/check/apply workflow. The builder does not need the Buddy server and
does not publish private local configuration.
