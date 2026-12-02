# SPDX-License-Identifier: MIT
"""Plain JSON data: read-only copies, encoding, and checks against a JSON Schema.

Data that crosses a boundary (scene data for the screen, capability arguments and
results, events for the cloud) is made of JSON values only, and checked where it is
made, so that a bad value fails at its publisher rather than inside another module.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Iterator, Mapping
from types import MappingProxyType
from typing import Any

from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import SchemaError, ValidationError, best_match


def frozen(name: str, data: Mapping[str, Any]) -> Mapping[str, Any]:
    """A deep, read-only copy of ``data``, made of JSON values only.

    Mappings become read-only mappings and lists become tuples, so that nobody can
    change what others hold. Raises ``ValueError``, naming ``name``, for data that does
    not convert to JSON: keys that are not strings, numbers that are not finite (JSON has
    no NaN), other objects such as dates.
    """
    if not isinstance(data, Mapping):
        raise ValueError(f"{name} must be a mapping, got {type(data).__name__}")
    try:
        text = json.dumps(data, allow_nan=False, default=_thaw)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must convert to JSON: {error}") from None
    return _freeze(json.loads(text))


def encode(value: Any) -> str:
    """The JSON text of ``value``. Read-only mappings encode as objects and tuples as
    arrays; NaN is refused, as JSON has none and the receiver would drop the message."""
    return json.dumps(value, allow_nan=False, default=_thaw)


def plain(value: Any) -> Any:
    """``value`` with read-only mappings and tuples turned back into dicts and lists."""
    return json.loads(encode(value))


# Fixed by ai-platform's ADR-0014, for every protocol it holds: arrays and objects nest at
# most this deep, the outermost counted.
JSON_DEPTH = 64

# What nests in a JSON text, found past its strings: a string, or a bracket. A string
# without its closing quote runs to the end of the text, which is no JSON then, so that
# each character is read once: a pattern that needed the closing quote would try again
# from each escaped quote, in time that grows with the square of the text's length (two
# hours for 1 MiB on the Pi, 2026-11-19). ai-cloud reads strings with the same pattern.
_NESTING = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"?|[\[\]{}]')
# What no side can hold in a name or a string (ADR-0014): U+0000, and a lone surrogate,
# which UTF-8 cannot encode. ``json`` joins an escaped pair into the code point it spells.
_UNHOLDABLE = re.compile(r"[\x00\ud800-\udfff]")


def read_json(text: str | bytes) -> Any:
    """``text``, UTF-8 if it is bytes, as JSON that every side can hold (ai-platform's
    ADR-0014): ``ValueError`` for a text that is not JSON, NaN and Infinity included, that
    nests deeper than ``JSON_DEPTH``, that holds a U+0000 or a lone surrogate, a number
    past a double's range, written with a fraction or an exponent or as an integer, or a
    name twice in an object. The nesting is counted before the text is parsed, so that
    the answer depends on the text, not on where the parser gives up; so is an integer's
    range, which ``int`` would take or refuse by its length (``sys.int_info``), and which
    a reader in JavaScript takes for an infinity. A repeated name is refused, as ADR-0014
    allows, because ``json`` would keep only its last value: a U+0000 in a value it
    dropped would pass unseen. ai-cloud reads JSON by the same rules. The error names the
    rule broken, never the text."""
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("the text is not UTF-8") from None
    depth = 0
    for token in _NESTING.finditer(text):
        bracket = token.group()
        if bracket in ("[", "{"):
            depth += 1
            if depth > JSON_DEPTH:
                raise ValueError(f"the text nests deeper than {JSON_DEPTH}")
        elif bracket in ("]", "}"):
            depth -= 1
    try:
        value = json.loads(
            text,
            parse_constant=_no_constant,
            parse_float=_double,
            parse_int=_integer,
            object_pairs_hook=_object,
        )
    except json.JSONDecodeError:
        raise ValueError("the text is not JSON") from None
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item.values())
            pending.extend(item.keys())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str) and _UNHOLDABLE.search(item):
            raise ValueError("the text holds a U+0000 or a lone surrogate")
    return value


def write_json(value: Any) -> str:
    """The JSON text of ``value``, as ``encode`` writes it, if every side can hold it
    (ai-platform's ADR-0014): ``ValueError`` otherwise, naming the rule broken, never the
    value. What the robot sends, it could read itself (``read_json``)."""
    text = encode(value)
    read_json(text)
    return text


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """For ``json.loads``: an object, unless it holds a name twice."""
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("the text repeats a name in an object")
    return value


def _double(literal: str) -> float:
    number = float(literal)
    if not math.isfinite(number):
        raise ValueError("a number is past a double")
    return number


def _integer(literal: str) -> int:
    # float() reads any number of digits, where int() takes at most sys.int_info's 4,300.
    _double(literal)
    return int(literal)


def _thaw(value: Any) -> Any:
    """For ``json.dumps``: read-only mappings convert like dicts; nothing else does."""
    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError(f"{type(value).__name__} is not JSON")


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def ecma_end(pattern: str) -> str:
    r"""``pattern`` for Python's ``re``, whose ``$`` also matches before a last newline:
    JSON Schema's patterns are ECMA-262's, whose ``$`` matches at the very end only, as
    Python's ``\Z`` does. Only a ``$`` that ends the pattern, unescaped, is an anchor here;
    the protocols' patterns have no other (tests/test_data.py)."""
    body = pattern.removesuffix("$")
    if body == pattern:
        return pattern
    backslashes = len(body) - len(body.rstrip("\\"))
    return pattern if backslashes % 2 else body + r"\Z"


def _pattern(
    validator: Any, pattern: str, instance: Any, _schema: Mapping[str, Any]
) -> Iterator[ValidationError]:
    """JSON Schema's ``pattern``, with its end read as ECMA-262 reads it."""
    if validator.is_type(instance, "string") and not re.search(ecma_end(pattern), instance):
        yield ValidationError("does not match the pattern")


_UNIQUE_ITEMS = Draft202012Validator.VALIDATORS["uniqueItems"]


def _unique_items(
    validator: Any, unique: bool, instance: Any, schema: Mapping[str, Any]
) -> Iterator[ValidationError]:
    """JSON Schema's ``uniqueItems``, on an array that its own schema's ``maxItems`` and
    ``items`` allow: any other fails those. jsonschema compares each item with every other
    when they cannot be sorted: a cloud's hello with 4,000 objects in ``events`` took 16 s
    on the Pi (2026-11-19). ai-cloud guards it the same way, and the tests check that the
    protocols bound every such array (tests/test_data.py)."""
    if not validator.is_type(instance, "array"):
        return
    if len(instance) > schema.get("maxItems", len(instance)):
        return
    items = schema.get("items")
    if items is not None and any(
        next(validator.descend(item, items), None) is not None for item in instance
    ):
        return
    yield from _UNIQUE_ITEMS(validator, unique, instance, schema)


# Read-only mappings and tuples pass as JSON objects and arrays, patterns end where
# ECMA-262's end, and uniqueItems takes no longer than the array's other rules allow.
_Validator = validators.extend(
    Draft202012Validator,
    {"pattern": _pattern, "uniqueItems": _unique_items},
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine_many(
        {
            "object": lambda _, value: isinstance(value, Mapping),
            "array": lambda _, value: isinstance(value, list | tuple),
        }
    ),
)


class Schema:
    """A JSON Schema (2020-12 unless it names another dialect), checked when it is
    made: ``ValueError`` names ``name`` if it is not a valid schema."""

    def __init__(self, name: str, schema: Mapping[str, Any]) -> None:
        self.schema = plain(schema)
        try:
            _Validator.check_schema(self.schema)
        except SchemaError as error:
            raise ValueError(f"{name} is not a valid JSON Schema: {error.message}") from None
        self._validator = _Validator(self.schema)

    @classmethod
    def definitions(
        cls, name: str, root: Mapping[str, Any], names: Iterable[str]
    ) -> dict[str, Schema]:
        """The schema of each of ``names``, definitions in ``$defs`` of ``root``, which is
        checked once for all of them: checking a protocol's schema takes about 70 ms
        (ai-robot's dev log, 2026-12-03). ``ValueError`` names ``name`` if it is not a
        valid schema, or lacks one of ``names``."""
        whole = cls(name, root)
        made: dict[str, Schema] = {}
        for each in names:
            if each not in whole.schema.get("$defs", {}):
                raise ValueError(f"{name} has no definition {each!r}")
            schema = cls.__new__(cls)
            schema.schema = {**whole.schema, "$ref": f"#/$defs/{each}"}
            schema._validator = _Validator(schema.schema)
            made[each] = schema
        return made

    def problem(self, instance: Any) -> str | None:
        """What is wrong with ``instance``, or ``None`` if it matches: where, and the rule
        it breaks, never the value, which may be a password or a token. It is the first
        rule broken, in the schema's order, where jsonschema's ``is_valid`` stops too:
        ``best_match`` over every error built one for each item of a 1 MiB array, 75,000
        of them in 2.5 to 5 s (ai-platform's dev log, 2026-11-20; the Pi, 2026-11-21). Ajv
        also returns after the first error unless ``allErrors`` is set, which its security
        page says not to do in production (ajv.js.org, Options and Security, read
        2026-11-21); ai-cloud does the same."""
        error = next(self._validator.iter_errors(instance), None)
        # best_match descends into an anyOf's or a oneOf's own errors, which it holds already.
        return None if error is None else _describe(best_match([error]))


def _describe(error: ValidationError) -> str:
    """Where ``error`` is and which rule it breaks: jsonschema's own messages quote the
    value, and problems are logged and sent."""
    where = ".".join(str(part) for part in error.absolute_path)
    match error.validator:
        case "required":
            # It quotes the missing property's name, which the schema defines.
            rule = error.message
        case "type":
            rule = f"must be of type {error.validator_value}"
        case None:
            # A subschema that is false.
            rule = "is not allowed"
        case _:
            rule = f"breaks {error.validator} {json.dumps(error.validator_value)}"
    return f"{where}: {rule}" if where else rule
