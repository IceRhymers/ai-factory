"""PROTOCOL.md: the whole file for people, and each role's sections of it.

A role's sections are cut from the file rendered for that role, so they say
what the role can do: its tool names, and nothing about tools it lacks. The
text before the first section is for people only.
"""

from ai_factory.catalog.load import PROTOCOL_TEMPLATE, RoleMeta, section_slug
from ai_factory.render.jinja import MISSING, Helpers, RenderError, render
from ai_factory.spec.model import FactorySpec, Harness

SECTION = "## "


def people_protocol(spec: FactorySpec) -> str:
    """PROTOCOL.md as the factory repo holds it, without its generated header."""
    return render(PROTOCOL_TEMPLATE, Helpers(spec).context())


def role_protocol(spec: FactorySpec, role: RoleMeta, harness: Harness) -> str:
    """The sections of PROTOCOL.md that end the role's instructions, in order."""
    text = render(PROTOCOL_TEMPLATE, Helpers(spec, role, harness, lenient=True).context())
    _, sections = split_sections(text)
    kept = []
    for slug in role.protocol:
        if slug not in sections:
            raise RenderError(f"{role.name}: PROTOCOL.md has no section `{slug}`")
        section = sections[slug]
        if MISSING in section:
            line = next(line for line in section.splitlines() if MISSING in line)
            raise RenderError(
                f"{role.name}: PROTOCOL.md's `{slug}` section names a tool the role "
                f"doesn't have: {line.strip()}"
            )
        kept.append(section)
    return "\n".join(section.rstrip("\n") + "\n" for section in kept)


def split_sections(text: str) -> tuple[str, dict[str, str]]:
    """The text before the first `## ` heading, and each section by its slug, from
    its heading to the next one."""
    intro: list[str] = []
    sections: dict[str, list[str]] = {}
    current = intro
    for line in text.splitlines(keepends=True):
        if line.startswith(SECTION):
            current = sections.setdefault(section_slug(line.removeprefix(SECTION)), [])
        current.append(line)
    return "".join(intro), {slug: "".join(lines) for slug, lines in sections.items()}
