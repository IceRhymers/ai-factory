"""Reads `factory.yaml` with line numbers and builds the FactorySpec.

Schema errors from pydantic become rule 1 issues (or the rule a field
belongs to), each with its path in the spec and its line.
"""

import difflib
import re
import types
import typing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.constructor import DuplicateKeyError
from ruamel.yaml.error import YAMLError
from ruamel.yaml.scalarbool import ScalarBoolean

from ai_factory.spec.issues import Issue, Loc
from ai_factory.spec.model import PATTERN_MESSAGES, FactorySpec


class SpecReadError(Exception):
    """The spec can't be read: a missing file or invalid YAML."""

    def __init__(self, message: str, line: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.line = line


@dataclass
class LoadedSpec:
    """A spec as read: the plain data, its line index and, if it is valid, the model."""

    source: str
    raw: Any
    lines: dict[Loc, int]
    spec: FactorySpec | None
    schema_issues: list[Issue]

    def line_of(self, loc: Loc) -> int | None:
        """The line of `loc`, or of its nearest parent the spec has."""
        for n in range(len(loc), -1, -1):
            if loc[:n] in self.lines:
                return self.lines[loc[:n]]
        return None


def load(path: Path) -> LoadedSpec:
    """Read a spec file. Raises SpecReadError if it can't be read."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise SpecReadError(f"{path} doesn't exist") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise SpecReadError(f"can't read {path}: {exc}") from None
    return parse(text, source=str(path))


def parse(text: str, source: str = "factory.yaml") -> LoadedSpec:
    """Parse spec text. Raises SpecReadError if it isn't YAML."""
    raw, lines = read_yaml(text)
    try:
        spec = FactorySpec.model_validate(raw)
    except ValidationError as exc:
        issues = [_issue(error, raw, lines) for error in exc.errors(include_url=False)]
        return LoadedSpec(source, raw, lines, None, issues)
    return LoadedSpec(source, raw, lines, spec, [])


def read_yaml(text: str) -> tuple[Any, dict[Loc, int]]:
    """Return the YAML as plain Python data, and the line (1-based) of each path."""
    yaml = YAML(typ="rt")
    try:
        data = yaml.load(text)
    except DuplicateKeyError as exc:
        match = re.search(r'duplicate key "([^"]*)"', exc.problem or "")
        key = f"`{match.group(1)}`" if match else "a key"
        line = exc.problem_mark.line + 1 if exc.problem_mark is not None else None
        raise SpecReadError(f"{key} is set twice in the same mapping", line) from None
    except YAMLError as exc:
        mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
        line = mark.line + 1 if mark is not None else None
        problem = getattr(exc, "problem", None) or str(exc).splitlines()[0]
        raise SpecReadError(f"not valid YAML: {problem}", line) from None
    lines: dict[Loc, int] = {(): 1}
    return _plain(data, (), lines), lines


def _plain(node: Any, loc: Loc, lines: dict[Loc, int]) -> Any:
    if isinstance(node, CommentedMap):
        out: dict[str, Any] = {}
        for key, value in node.items():
            name = key if isinstance(key, str) else str(key)
            try:
                lines[(*loc, name)] = node.lc.key(key)[0] + 1
            except (KeyError, TypeError, AttributeError):
                lines[(*loc, name)] = lines.get(loc, 1)
            out[name] = _plain(value, (*loc, name), lines)
        return out
    if isinstance(node, CommentedSeq):
        items: list[Any] = []
        for index, value in enumerate(node):
            try:
                lines[(*loc, index)] = node.lc.item(index)[0] + 1
            except (KeyError, TypeError, AttributeError):
                lines[(*loc, index)] = lines.get(loc, 1)
            items.append(_plain(value, (*loc, index), lines))
        return items
    if isinstance(node, ScalarBoolean):
        return bool(node)
    for kind in (bool, int, float, str):
        if isinstance(node, kind):
            return kind(node)
    return node


# pydantic errors → issues

_RULE_BY_PATH: list[tuple[Loc, int]] = [
    (("inference", "identity"), 18),
    (("intake", "triage", "default"), 7),
    (("inference", "harness"), 5),
    (("roles", "*", "harness"), 5),
    (("roles", "custom", "*", "harness"), 5),
    (("intake", "goals", "*", "key"), 16),
    (("automations", "*", "rrule"), 6),
]


def _rule_for(loc: Loc) -> int:
    for pattern, rule in _RULE_BY_PATH:
        if len(pattern) == len(loc) and all(
            p in ("*", part) for p, part in zip(pattern, loc, strict=True)
        ):
            return rule
    return 1


def _clean_loc(loc: tuple[int | str, ...], raw: Any, error_type: str) -> Loc:
    """Drop the parts pydantic adds that aren't in the spec: union tags and `[key]`."""
    out: list[str | int] = []
    node = raw
    for index, part in enumerate(loc):
        last = index == len(loc) - 1
        in_list = isinstance(node, list) and isinstance(part, int) and 0 <= part < len(node)
        if in_list or (isinstance(node, dict) and part in node):
            node = node[part]
            out.append(part)
        elif last and error_type in ("missing", "union_tag_not_found"):
            out.append(part)
    return tuple(out)


def _issue(error: Any, raw: Any, lines: dict[Loc, int]) -> Issue:
    error_type: str = error["type"]
    loc = _clean_loc(error["loc"], raw, error_type)
    ctx: dict[str, Any] = error.get("ctx") or {}
    value = error.get("input")
    if error_type in ("union_tag_invalid", "union_tag_not_found"):
        tag = str(ctx.get("discriminator", "kind")).strip("'")
        if not loc or loc[-1] != tag:
            loc = (*loc, tag)
    key = next((str(part) for part in reversed(loc) if isinstance(part, str)), "the spec")
    fix: str | None
    if error["loc"] and error["loc"][-1] == "[key]":
        message, fix = (
            f"`{key}` can't be a name here",
            PATTERN_MESSAGES.get(str(ctx.get("pattern", "")), "rename it"),
        )
    else:
        message, fix = _describe(error_type, error["msg"], ctx, value, key, loc, raw)
    line = None
    for n in range(len(loc), -1, -1):
        if loc[:n] in lines:
            line = lines[loc[:n]]
            break
    return Issue(_rule_for(loc), loc, message, fix, line)


def _unquote(expected: Any) -> str:
    """pydantic's `'a', 'b' or 'c'` as `a, b or c`."""
    return str(expected).replace("'", "") if expected else "one of the listed values"


def _show(value: Any) -> str:
    if isinstance(value, bool):
        return f"`{str(value).lower()}`"
    if isinstance(value, dict):
        return "a mapping"
    if isinstance(value, list):
        return "a list"
    if value is None:
        return "empty"
    return f"`{value}`"


def _describe(
    error_type: str,
    pydantic_message: str,
    ctx: dict[str, Any],
    value: Any,
    key: str,
    loc: Loc,
    raw: Any,
) -> tuple[str, str | None]:
    if error_type == "missing":
        return f"`{key}` is required", f"add `{key}`"
    if error_type == "extra_forbidden":
        allowed = _allowed_keys(loc[:-1], raw)
        close = difflib.get_close_matches(key, allowed, n=1)
        if close:
            return f"unknown key `{key}`", f"did you mean `{close[0]}`?"
        if allowed:
            return f"unknown key `{key}`", f"remove it; the keys here are {', '.join(allowed)}"
        return f"unknown key `{key}`", "remove it"
    if error_type == "literal_error":
        return f"`{key}` can't be {_show(value)}", f"use {_unquote(ctx.get('expected'))}"
    if error_type == "string_pattern_mismatch":
        pattern = str(ctx.get("pattern", ""))
        hint = PATTERN_MESSAGES.get(pattern, f"it must match {pattern}")
        return f"`{key}` can't be {_show(value)}", hint
    if error_type == "union_tag_invalid":
        return (
            f"`{key}` can't be {_show(ctx.get('tag', value))}",
            f"use {_unquote(ctx.get('expected_tags'))}",
        )
    if error_type == "union_tag_not_found":
        return f"`{key}` is required", f"add `{key}`"
    if error_type == "string_type":
        field_pattern = _field_pattern(loc, raw)
        field_hint = PATTERN_MESSAGES.get(field_pattern) if field_pattern else None
        if field_hint and not isinstance(value, dict | list):
            return f"`{key}` can't be {_show(value)}", field_hint
        return f"`{key}` must be text, not {_show(value)}", None
    if error_type == "value_error":
        text = pydantic_message.removeprefix("Value error, ")
        message, _, fix = text.partition("; ")
        return f"`{key}`: {message}", fix or None
    if error_type in ("model_type", "model_attributes_type", "dict_type"):
        if not loc:
            return "the spec must be a mapping of sections", "start with spec_version: 1"
        return f"`{key}` must be a mapping, not {_show(value)}", "write its keys indented under it"
    if error_type == "list_type":
        return (
            f"`{key}` must be a list, not {_show(value)}",
            "write it as [a, b] or one - item a line",
        )
    if error_type in ("bool_type", "bool_parsing"):
        return f"`{key}` must be true or false, not {_show(value)}", None
    if error_type in ("int_type", "int_parsing", "int_from_float"):
        return f"`{key}` must be a whole number, not {_show(value)}", None
    if error_type in ("float_type", "float_parsing"):
        return f"`{key}` must be a number, not {_show(value)}", None
    if error_type in ("greater_than", "greater_than_equal"):
        bound = ctx.get("gt", ctx.get("ge"))
        more = "greater than" if error_type == "greater_than" else "at least"
        return f"`{key}` can't be {_show(value)}", f"use a number {more} {bound}"
    if error_type in ("too_short", "string_too_short"):
        least = ctx.get("min_length", 1)
        if least == 1:
            return f"`{key}` can't be empty", None
        return f"`{key}` needs at least {least} items", None
    if error_type in ("too_long", "string_too_long"):
        most = ctx.get("max_length")
        unit = "characters" if error_type == "string_too_long" else "items"
        return f"`{key}` has more than {most} {unit}", "shorten it"
    text = pydantic_message[:1].lower() + pydantic_message[1:]
    return f"`{key}`: {text}", None


def _field_pattern(loc: Loc, raw: Any) -> str | None:
    """The pattern of the string field at `loc`, if it has one."""
    if not loc or not isinstance(loc[-1], str):
        return None
    model = _model_at(loc[:-1], raw)
    info = model.model_fields.get(loc[-1]) if model is not None else None
    if info is None:
        return None
    stack: list[Any] = [*info.metadata, info.annotation]
    while stack:
        item = stack.pop()
        pattern = getattr(item, "pattern", None)
        if isinstance(pattern, str):
            return pattern
        stack.extend(typing.get_args(item))
        stack.extend(getattr(item, "__metadata__", ()))
    return None


def _allowed_keys(loc: Loc, raw: Any) -> list[str]:
    """The keys the model at `loc` accepts, for a "did you mean" hint."""
    model = _model_at(loc, raw)
    return list(model.model_fields) if model is not None else []


def _unwrap(tp: Any, node: Any) -> Any:
    """Strip Annotated and Optional, and pick a tagged union's member by `kind`."""
    while True:
        origin = typing.get_origin(tp)
        if origin is typing.Annotated:
            tp = typing.get_args(tp)[0]
        elif origin in (typing.Union, types.UnionType):
            members = [arg for arg in typing.get_args(tp) if arg is not type(None)]
            models = [m for m in members if isinstance(m, type) and issubclass(m, BaseModel)]
            if len(members) == 1:
                tp = members[0]
            elif models and isinstance(node, dict):
                kind = node.get("kind")
                match = [m for m in models if kind in _literal_values(m, "kind")]
                return match[0] if match else None
            else:
                return None
        else:
            return tp


def _literal_values(model: type[BaseModel], field: str) -> tuple[Any, ...]:
    info = model.model_fields.get(field)
    return typing.get_args(info.annotation) if info is not None else ()


def _model_at(loc: Loc, raw: Any) -> type[BaseModel] | None:
    tp: Any = FactorySpec
    node = raw
    for part in loc:
        tp = _unwrap(tp, node)
        origin = typing.get_origin(tp)
        if isinstance(tp, type) and issubclass(tp, BaseModel) and part in tp.model_fields:
            tp = tp.model_fields[part].annotation
        elif origin is list and isinstance(part, int):
            tp = typing.get_args(tp)[0]
        elif origin is dict:
            tp = typing.get_args(tp)[1]
        else:
            return None
        node = _child(node, part)
    tp = _unwrap(tp, node)
    return tp if isinstance(tp, type) and issubclass(tp, BaseModel) else None


def _child(node: Any, part: str | int) -> Any:
    if isinstance(node, dict):
        return node.get(part)
    if isinstance(node, list) and isinstance(part, int) and 0 <= part < len(node):
        return node[part]
    return None
