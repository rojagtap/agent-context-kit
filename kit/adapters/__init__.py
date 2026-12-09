"""Discovered adapters; add a module and a @register implementation."""
from kit.registry import discover

ADAPTERS = {}


def register(implementation):
    value = implementation
    if value.name in ADAPTERS:
        raise ValueError(f"duplicate adapters registration: {value.name}")
    ADAPTERS[value.name] = value
    globals()[implementation.__name__] = implementation
    return implementation


from .base import Adapter
discover(__name__, __path__)
