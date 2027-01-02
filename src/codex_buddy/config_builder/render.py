"""Pure, ordered, non-recursive section templating."""

import re
from dataclasses import dataclass

from .model import DocumentInput, Layout


PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_-]*)\s*\}\}")


@dataclass(frozen=True, slots=True)
class Rendered:
    """Rendered document together with included and omitted section IDs."""

    text: str
    included: tuple[str, ...]
    omitted: tuple[str, ...]


def render(layout: Layout, data: DocumentInput, required: tuple[str, ...] = ()) -> Rendered:
    """Omit empty sections; reject partial sections, unknown keys, or missing requirements."""
    section_ids = {section.id for section in layout.sections}
    if set(required) - section_ids:
        raise ValueError(f"Unknown required sections: {sorted(set(required) - section_ids)}")
    used: set[str] = set()
    for section in layout.sections:
        for template in (section.heading, section.body):
            if "{{" in PLACEHOLDER.sub("", template) or "}}" in PLACEHOLDER.sub("", template):
                raise ValueError(f"Invalid placeholder in {section.id}")
            used.update(PLACEHOLDER.findall(template))
    if set(data.values) - used:
        raise ValueError(f"{data.key}: unknown rendering keys {sorted(set(data.values) - used)}")
    included, omitted, chunks = [], [], []
    for section in layout.sections:
        variables = set(PLACEHOLDER.findall(section.heading + "\n" + section.body))
        if not variables:
            raise ValueError(f"{section.id}: section template requires at least one placeholder")
        present = {var for var in variables if data.values.get(var, "").strip()}
        if not present:
            if section.required or section.id in required:
                raise ValueError(f"{data.key}: required section missing: {section.id}")
            omitted.append(section.id)
            continue
        if present != variables:
            raise ValueError(
                f"{data.key}: partial section {section.id}: missing {sorted(variables - present)}"
            )

        def substitute(match: re.Match[str]) -> str:
            return data.values[match[1]].strip()

        heading = PLACEHOLDER.sub(substitute, section.heading).strip()
        body = PLACEHOLDER.sub(substitute, section.body).strip()
        chunks.append("\n\n".join(part for part in (heading, body) if part))
        included.append(section.id)
    return Rendered("\n\n".join(chunks) + ("\n" if chunks else ""), tuple(included), tuple(omitted))
