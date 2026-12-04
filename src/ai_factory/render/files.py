"""Every file `aif render` writes into the factory repo, and the full check of a
spec: rules 1 to 18, with rule 13 run on the bundles a fresh render makes."""

from dataclasses import dataclass, field
from pathlib import Path

from ai_factory import __version__
from ai_factory.catalog.load import CHECK_WORKFLOW_TEMPLATE
from ai_factory.render.automations import automation_files
from ai_factory.render.bundle import Bundle, bundles
from ai_factory.render.jinja import Helpers, RenderError, render
from ai_factory.render.omnigent_check import RULE, check_bundles
from ai_factory.render.pipeline import pipeline_dot, pipeline_svg
from ai_factory.render.protocol import people_protocol
from ai_factory.render.tree import with_header
from ai_factory.spec.issues import Issue
from ai_factory.spec.load import LoadedSpec
from ai_factory.spec.model import FactorySpec
from ai_factory.spec.validate import located, validate

PROTOCOL = "PROTOCOL.md"
PIPELINE_DOT = "docs/pipeline.dot"
PIPELINE_SVG = "docs/pipeline.svg"
CHECK_WORKFLOW = ".github/workflows/check.yml"


@dataclass(frozen=True)
class Tree:
    """A fresh render of a factory repo's generated files."""

    files: dict[str, str]
    """Each file's text, by its path in the factory repo, in path order."""
    bundles: list[Bundle]
    warnings: list[str] = field(default_factory=list)


def render_tree(spec: FactorySpec, root: Path, *, dot: str | None = None) -> Tree:
    """Every generated file. `root` is the factory repo, which holds the
    overlays and prompts the spec names. `dot` is Graphviz's `dot`; without it,
    the tree has no SVG. Raises RenderError for a template that can't render."""
    files = {PROTOCOL: with_header(PROTOCOL, people_protocol(spec))}
    rendered = bundles(spec, root)
    for bundle in rendered:
        files.update({f"{bundle.directory}/{path}": text for path, text in bundle.files.items()})
    files.update(automation_files(spec, root))
    graph = pipeline_dot(spec)
    files[PIPELINE_DOT] = with_header(PIPELINE_DOT, graph)
    warnings = []
    if dot is not None:
        try:
            files[PIPELINE_SVG] = with_header(PIPELINE_SVG, pipeline_svg(graph, dot))
        except RuntimeError as error:
            warnings.append(f"{error}; {PIPELINE_SVG} isn't drawn")
    workflow = render(CHECK_WORKFLOW_TEMPLATE, Helpers(spec).context(version=__version__))
    files[CHECK_WORKFLOW] = with_header(CHECK_WORKFLOW, workflow)
    return Tree(dict(sorted(files.items())), rendered, warnings)


@dataclass(frozen=True)
class Checked:
    issues: list[Issue]
    """Every issue, with its line, in the order they appear in the spec."""
    tree: Tree | None
    """The render the bundle checks ran on; None unless the spec is valid."""


def check(loaded: LoadedSpec, root: Path, *, dot: str | None = None) -> Checked:
    """Rules 1 to 18 on a loaded spec. Rule 13 renders the tree, so it runs only
    once the other rules pass; a template that can't render is a rule 13 issue
    too, at the overlay or prompt that broke it."""
    issues = validate(loaded)
    if issues or loaded.spec is None:
        return Checked(issues, None)
    try:
        tree = render_tree(loaded.spec, root, dot=dot)
    except RenderError as error:
        return Checked(located(loaded, [Issue(RULE, error.loc, error.message)]), None)
    issues = located(loaded, check_bundles(loaded.spec, tree.bundles))
    return Checked(issues, None if issues else tree)
