from __future__ import annotations

import importlib


class LazyModule:
    def __init__(self, name: str):
        object.__setattr__(self, "_lazy_name", name)
        object.__setattr__(self, "_lazy_real", None)

    def _load(self):
        real = object.__getattribute__(self, "_lazy_real")
        if real is None:
            real = importlib.import_module(
                object.__getattribute__(self, "_lazy_name"))
            object.__setattr__(self, "_lazy_real", real)
        return real

    @property
    def loaded(self) -> bool:
        return object.__getattribute__(self, "_lazy_real") is not None

    def __getattr__(self, item):
        return getattr(self._load(), item)

    def __setattr__(self, item, value):
        setattr(self._load(), item, value)

    def __dir__(self):
        return dir(self._load())

    def __repr__(self):
        name = object.__getattribute__(self, "_lazy_name")
        state = "loaded" if self.loaded else "not loaded"
        return f"<LazyModule {name!r} ({state})>"
