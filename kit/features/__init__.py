"""Discovered features; add a module and a @register implementation."""
from kit.registry import discover

FEATURES = {}


def register(implementation):
    value = implementation()
    if value.name in FEATURES:
        raise ValueError(f"duplicate features registration: {value.name}")
    FEATURES[value.name] = value
    globals()[implementation.__name__] = implementation
    return implementation


from .base import Feature, HookFeature
discover(__name__, __path__)
FEATURES = dict(sorted(FEATURES.items(), key=lambda item: item[1].order))
