"""Cells-backed object projection at JSON boundaries, not a schema engine."""

from collections.abc import Callable

from cells import json


def project(value: object):
    """Project an explicitly selected DTO with Cells UniversalSerializer."""
    return json.UniversalSerializer(fail_on_circular=True).encode(value)


def encode(value: object) -> str:
    """Serialize through Cells, including custom wire-shape hooks."""
    return json.UniversalSerializer(fail_on_circular=True).dumps(
        value, recursive=True, separators=(",", ":")
    )


def construct_record[T](constructor: Callable[..., T], data: object) -> T:
    """Bind a raw record to its exact keyword-only constructor.

    The constructor owns required fields and rejects unknown fields.
    This is shallow binding, not type coercion or recursive deserialization.
    """
    try:
        return constructor(**data)
    except TypeError as exc:
        raise ValueError("Invalid record fields") from exc
