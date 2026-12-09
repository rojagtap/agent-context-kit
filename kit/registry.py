"""Discover modules; each implementation registers itself in its package."""
from importlib import import_module
from pkgutil import iter_modules


def discover(package, path):
    for module in sorted(iter_modules(path), key=lambda item: item.name):
        if module.name != "base":
            import_module(f"{package}.{module.name}")
