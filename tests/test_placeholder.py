"""Placeholder test: proves the package installs and CI runs on both systems."""

import ipiguard


def test_package_imports() -> None:
    assert ipiguard.__version__ == "0.0.0"
