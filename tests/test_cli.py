"""Acceptance tests for KRA-33: the project installs and the CLI answers --help."""

import importlib
import shutil
import subprocess
import sysconfig


def test_package_is_importable():
    importlib.import_module("hn_data_lab")


def test_cli_help_exits_zero_and_prints_usage():
    # Run the installed console script, not main() directly: this is what
    # proves the `hn-lab` entry point in pyproject.toml is wired up.
    hn_lab = shutil.which("hn-lab", path=sysconfig.get_path("scripts"))
    assert hn_lab is not None, "the hn-lab command is not installed"

    result = subprocess.run(
        [hn_lab, "--help"], check=False, capture_output=True, text=True
    )

    assert result.returncode == 0
    assert result.stdout.startswith("usage: hn-lab")
