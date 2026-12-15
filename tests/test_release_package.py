"""Check the actual release archive with explicitly mocked external prerequisites."""

import hashlib
import json
import shutil

# Reviewed test harness: fixed commands and isolated fixture paths; no shell interpolation.
import subprocess  # nosec B404
import sys
import tarfile
from pathlib import Path

import pytest

from scripts import version_plan
from scripts.build_release import build_archive

ROOT = Path(__file__).resolve().parents[1]
TAG = "v" + (ROOT / "version").read_text().strip().removeprefix("v")


@pytest.fixture()
def staged(tmp_path):
    """Return the tree the release workflow packages: the base stamped over placeholders."""
    root = tmp_path / "tree"
    shutil.copytree(
        ROOT,
        root,
        ignore=shutil.ignore_patterns(
            ".git", ".venv*", "__pycache__", "*.pyc", "release-dist"
        ),
    )
    policy = json.loads((root / ".release-policy.json").read_text())
    version_plan.sync_versions(
        root,
        policy,
        version_plan.create_plan(
            TAG.removeprefix("v"), "stable", None, "0" * 40, policy
        ),
    )
    return root


def test_archive_contains_the_versioned_runtime(staged, tmp_path):
    """Verify archived bytes, reproducibility, installer mode and extracted imports."""
    archive = build_archive(staged, TAG, tmp_path)
    assert (
        f'version = "{TAG.removeprefix("v")}"'
        in (staged / "pyproject.toml").read_text()
    )
    first_bytes = archive.read_bytes()
    checksum = archive.with_suffix(".gz.sha256").read_text().split()[0]
    assert hashlib.sha256(first_bytes).hexdigest() == checksum
    assert build_archive(staged, TAG, tmp_path).read_bytes() == first_bytes
    with tarfile.open(archive) as package:
        assert set(package.getnames()) == {
            f"dbus-virtual-battery/{name}"
            for name in json.loads((staged / ".release-package.json").read_text())[
                "include"
            ]
        }
        assert package.getmember("dbus-virtual-battery/setup").mode == 0o755
        package.extractall(tmp_path / "extracted", filter="data")
    root = tmp_path / "extracted/dbus-virtual-battery"
    assert (root / "version").read_text().strip() == TAG
    subprocess.run(  # nosec B603
        [
            sys.executable,
            str(root / "install.py"),
            "--destdir",
            str(tmp_path / "stage"),
        ],
        check=True,
    )
    assert (tmp_path / "stage/data/dbus-virtual-battery/setup").is_file()
    # Reviewed test harness: fixed commands and isolated fixture paths; no shell interpolation.
    subprocess.run(["bash", "-n", str(root / "setup")], check=True)  # nosec B603, B607
    # The separately installed dbus_shared and device drivers are explicit
    # prerequisites, mocked only at their boundary. The calculator and CLI
    # come from the downloaded-layout entrypoint, outside this checkout.
    smoke = """
import runpy
import sys
from unittest.mock import Mock
adapters = runpy.run_path(sys.argv[2])["driver_modules"]()
sys.modules.update(adapters)
entry = runpy.run_path(sys.argv[1] + "/dbus-virtual-battery.py", run_name="package_smoke")
assert entry["VERSION"] == sys.argv[3]
assert adapters["dbus_shared"].VERSION != entry["VERSION"]
state = entry["calculate_virtual_battery"](52, 20, [{"voltage": 52, "current": 5, "soc": 80}], 280)
assert state["current"] == 15 and state["power"] == 780
main = entry["main"]
factory = Mock()
main.__globals__["VirtualBatteryService"] = factory
main.__globals__["sleep"] = Mock()
sys.argv = ["dbus-virtual-battery.py", "--smartshunt-index", "1"]
main()
assert factory.call_args.kwargs["smartshunt_index"] == 1
"""
    # Reviewed test harness: fixed commands and isolated fixture paths; no shell interpolation.
    subprocess.run(  # nosec B603
        [
            sys.executable,
            "-I",
            "-c",
            smoke,
            str(root),
            str(ROOT / "tests/fake_dbus.py"),
            TAG.removeprefix("v"),
        ],
        cwd=tmp_path,
        check=True,
    )


def test_release_tag_must_match_version(tmp_path):
    """Prevent publication under a tag that disagrees with installer metadata."""
    with pytest.raises(ValueError, match="committed version"):
        build_archive(ROOT, "v0.0.0", tmp_path)
