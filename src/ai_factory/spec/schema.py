"""The FactorySpec's JSON Schema, for editors.

The repo commits it as schema/factory-spec.v1.json; a test fails if it is stale.
"""

import json
from typing import Any

from ai_factory.spec.model import FactorySpec

SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"


def factory_spec_schema() -> dict[str, Any]:
    schema = FactorySpec.model_json_schema(mode="validation")
    return {"$schema": SCHEMA_DIALECT, **_one_line_descriptions(schema)}


def _one_line_descriptions(node: Any) -> Any:
    """Docstrings wrap; descriptions in an editor's tooltip shouldn't."""
    if isinstance(node, dict):
        return {
            key: " ".join(value.split())
            if key == "description" and isinstance(value, str)
            else _one_line_descriptions(value)
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [_one_line_descriptions(item) for item in node]
    return node


def schema_text() -> str:
    return json.dumps(factory_spec_schema(), indent=2, ensure_ascii=False) + "\n"
