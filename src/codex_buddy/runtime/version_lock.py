"""Codex App Server version lock: parse, assess, remember (ADR-0009).

The App Server initialize response carries no version field; the Codex
version is embedded in ``userAgent``. Buddy therefore locks to the
versions it has actually verified and warns outside them, instead of
fingerprinting the exported protocol schema. Parsing is defensive: an
unparseable userAgent yields an unknown version and never breaks the
connection.
"""

import re
from dataclasses import dataclass


# ``name/version (platform...) ...`` — version may carry a prerelease
# suffix such as ``0.164.0-alpha.9``.
_USER_AGENT = re.compile(r"^[^/\s]+/(\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z.-]+)?)(?:\s|$)")
_SPEC = re.compile(r"^\d+(?:\.\d+){1,2}$")


@dataclass(frozen=True, slots=True, kw_only=True)
class VerifiedVersion:
    """One verified Codex version prefix and how it was verified.

    ``spec`` is a dotted prefix: ``0.164`` matches every ``0.164.x``
    build (including prerelease suffixes), ``0.177.1`` matches that
    patch line. ``level`` records the evidence honestly: ``live``
    (real model chain), ``regression`` (mock-upstream protocol
    regression), or ``operator`` (declared in deployment config).
    """

    spec: str
    level: str

    def matches(self, version: str) -> bool:
        """Report whether a parsed version falls under this prefix."""
        core = version.split("-", 1)[0].split(".")
        return core[: len(self.spec.split("."))] == self.spec.split(".")


# Built-in verified set. Extend only with observed evidence; operators
# extend per deployment via ``codex_verified_versions`` config instead
# of waiting for a Buddy release.
BUILTIN_VERIFIED: tuple[VerifiedVersion, ...] = (
    VerifiedVersion(spec="0.164", level="live"),
    VerifiedVersion(spec="0.177.1", level="regression"),
)


@dataclass(frozen=True, slots=True, kw_only=True)
class CodexServerInfo:
    """Initialize-response facts Buddy keeps about the App Server."""

    version: str | None
    platform_family: str | None
    platform_os: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class VersionAssessment:
    """Lock verdict for one observed server.

    ``verified`` is True inside the verified set, False outside it,
    and None when the version could not be parsed at all.
    """

    info: CodexServerInfo
    verified: bool | None
    level: str | None


def parse_server_info(result: object) -> CodexServerInfo:
    """Decode an initialize result defensively; never raise."""
    if not isinstance(result, dict):
        return CodexServerInfo(version=None, platform_family=None, platform_os=None)
    agent = result.get("userAgent")
    version = None
    if isinstance(agent, str):
        match = _USER_AGENT.match(agent.strip())
        if match:
            version = match.group(1)
    family = result.get("platformFamily")
    system = result.get("platformOs")
    return CodexServerInfo(
        version=version,
        platform_family=family if isinstance(family, str) and family else None,
        platform_os=system if isinstance(system, str) and system else None,
    )


def validate_version_specs(specs: object) -> tuple[str, ...]:
    """Validate operator-declared verified version prefixes."""
    if (
        not isinstance(specs, (list, tuple))
        or len(specs) > 16
        or any(not isinstance(s, str) or not _SPEC.fullmatch(s) for s in specs)
        or len(set(specs)) != len(specs)
    ):
        raise ValueError("Invalid codex_verified_versions")
    return tuple(specs)


def assess(info: CodexServerInfo, operator_specs: tuple[str, ...] = ()) -> VersionAssessment:
    """Assess one observed server against built-in + operator specs."""
    if info.version is None:
        return VersionAssessment(info=info, verified=None, level=None)
    entries = BUILTIN_VERIFIED + tuple(
        VerifiedVersion(spec=spec, level="operator") for spec in operator_specs
    )
    for entry in entries:
        if entry.matches(info.version):
            return VersionAssessment(info=info, verified=True, level=entry.level)
    return VersionAssessment(info=info, verified=False, level=None)


class CodexVersionState:
    """Last observed App Server version assessment, shared per deployment.

    One instance rides on the Config (like the workspace catalog) so
    every connection — supervision, discovery, probes — reports into
    the same place the health payload reads from. ``observe`` returns
    the assessment plus whether this verdict is new, so callers warn
    once per distinct version instead of on every reconnect.
    """

    def __init__(self) -> None:
        """Start unobserved: no connection has initialized yet."""
        self._assessment: VersionAssessment | None = None
        self._warned: set[tuple[str | None, bool | None]] = set()

    def observe(
        self, info: CodexServerInfo, operator_specs: tuple[str, ...] = ()
    ) -> tuple[VersionAssessment, bool]:
        """Record one initialize observation; report if it needs a warning."""
        assessment = assess(info, operator_specs)
        self._assessment = assessment
        key = (info.version, assessment.verified)
        warn = assessment.verified is not True and key not in self._warned
        if warn:
            self._warned.add(key)
        return assessment, warn

    def snapshot(self) -> dict[str, object] | None:
        """Project the last assessment for the health payload."""
        if self._assessment is None:
            return None
        info = self._assessment.info
        return {
            "version": info.version,
            "platform_os": info.platform_os,
            "verified": self._assessment.verified,
            "level": self._assessment.level,
        }
