"""Generic field validators shared across domain modules.

These helpers belong to no single domain: callers pass their own domain
error so a shared helper never misclassifies another domain's rejection.
The default remains CompositionError for composition's own call sites.
"""

import re

from codex_buddy.domain.errors import CompositionError


def identity(value: object, error: type[ValueError] = CompositionError) -> str:
    """Validate an opaque local identifier, independent of predefined roles."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
        raise error("Invalid plan identity")
    return value


def bounded_text(value: object, limit: int, error: type[ValueError] = CompositionError) -> str:
    """Require bounded, nonempty authored instructions."""
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
        raise error("Invalid plan text")
    return value.strip()
