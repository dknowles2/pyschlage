"""Tests for importing the Bluetooth LE package without its dependencies."""

import importlib
import sys
from unittest import mock

import pytest


def import_without(module: str) -> None:
    """Imports pyschlage.ble afresh, with one module made unimportable."""
    with mock.patch.dict(sys.modules):
        # Also remove submodules. A cached submodule would import without its parent.
        stale = ("pyschlage.ble", module)
        for name in list(sys.modules):
            if name in stale or name.startswith(tuple(f"{s}." for s in stale)):
                del sys.modules[name]
        sys.modules[module] = None  # type: ignore[assignment]
        importlib.import_module("pyschlage.ble")


@pytest.mark.parametrize("module", ["bleak", "cbor2", "Crypto"])
def test_names_the_extra_when_a_dependency_is_missing(module: str) -> None:
    with pytest.raises(ImportError, match=r"pip install pyschlage\[ble\]"):
        import_without(module)


def test_leaves_any_other_missing_module_alone() -> None:
    with pytest.raises(ModuleNotFoundError, match="pyschlage.device"):
        import_without("pyschlage.device")
