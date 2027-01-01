# Local Codex configuration builder

The [AI operator guide / configuration contract](../../src/codex_buddy/config_builder/resources/OPERATOR-GUIDE.md)
is the single maintained source for the local builder's source schema, rendering,
catalog reference, platform compatibility, review and application behavior.
It is packaged in the wheel so `buddy-config help` works independently of a
checkout. Use `buddy-config --help` for the short command synopsis.

The builder remains independent of Buddy server settings and runtime controls.
