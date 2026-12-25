"""Lädt EntspanntReisen.pyw als Modul (die Endung .pyw kennt der normale Import nicht)."""

import importlib.util
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def app():
    loader = SourceFileLoader("entspannt_reisen", str(ROOT / "EntspanntReisen.pyw"))
    spec = importlib.util.spec_from_loader("entspannt_reisen", loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules["entspannt_reisen"] = module
    loader.exec_module(module)
    return module
