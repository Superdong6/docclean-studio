"""极简 JSON Schema 校验（足够覆盖模型输出契约，无第三方依赖）。"""

from __future__ import annotations

from typing import Any

TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "number": (int, float),
    "integer": int,
    "boolean": bool,
    "null": type(None),
}


def _type_ok(value: Any, expected: str) -> bool:
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    py = TYPES.get(expected)
    return py is None or isinstance(value, py)


def validate(instance: Any, schema: dict, path: str = "$") -> list[str]:
    errors: list[str] = []
    if not isinstance(schema, dict):
        return [f"{path}: schema 不是对象"]
    expected = schema.get("type")
    if expected:
        candidates = expected if isinstance(expected, list) else [expected]
        if not any(_type_ok(instance, t) for t in candidates):
            return [f"{path}: 期望 {expected}，实际 {type(instance).__name__}"]
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: 值 {instance!r} 不在允许范围 {schema['enum']}")
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}.{key}: 缺少必填字段")
        props = schema.get("properties", {})
        for key, value in instance.items():
            if key in props:
                errors.extend(validate(value, props[key], f"{path}.{key}"))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}.{key}: 不允许的字段")
    if isinstance(instance, list) and "items" in schema:
        for idx, item in enumerate(instance):
            errors.extend(validate(item, schema["items"], f"{path}[{idx}]"))
    if isinstance(instance, str):
        if len(instance) > schema.get("maxLength", 10 ** 9):
            errors.append(f"{path}: 长度超过 {schema['maxLength']}")
        if len(instance) < schema.get("minLength", 0):
            errors.append(f"{path}: 长度少于 {schema['minLength']}")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: 小于最小值 {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: 大于最大值 {schema['maximum']}")
    return errors
