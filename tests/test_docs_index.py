"""Documentation integrity: ADRs are indexed and relative links resolve."""

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")


def test_every_adr_is_indexed_in_docs_readme() -> None:
    index = (DOCS / "README.md").read_text(encoding="utf-8")
    for adr in sorted((DOCS / "adr").glob("*.md")):
        assert f"adr/{adr.name}" in index, f"{adr.name} missing from docs/README.md"


def test_relative_links_in_docs_resolve() -> None:
    pages = [ROOT / "AGENTS.md", ROOT / "AGENTS.override.md", *sorted(DOCS.rglob("*.md"))]
    for page in pages:
        for target in LINK.findall(page.read_text(encoding="utf-8")):
            if "://" in target or target.startswith(("#", "mailto:")):
                continue
            path = target.split("#", 1)[0]
            if path:
                assert (page.parent / path).resolve().exists(), (
                    f"{page.relative_to(ROOT)} links to missing {target}"
                )
