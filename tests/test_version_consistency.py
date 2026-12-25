"""The three version sources must never diverge.

The wheel ships the BUNDLED manifest (src/hermes_mobile_plugin/plugin.yaml),
not the root one. If they drift, a released wheel deploys a stale version
(the shadowing-version bug the CI release verify step catches). Pin that
root, bundled, and pyproject all report the same version.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _yaml_version(text: str) -> str:
    m = re.search(r'^version:\s*"?([^"\s]+)"?', text, re.M)
    assert m, "no version line found"
    return m.group(1)


def test_root_bundled_pyproject_versions_agree():
    root = _yaml_version((ROOT / "plugin.yaml").read_text())
    bundled = _yaml_version(
        (ROOT / "src" / "hermes_mobile_plugin" / "plugin.yaml").read_text())
    m = re.search(r'^version\s*=\s*"([^"]+)"',
                  (ROOT / "pyproject.toml").read_text(), re.M)
    assert m, "no version in pyproject.toml"
    py = m.group(1)
    assert bundled == root, (
        f"bundled plugin.yaml ({bundled}) diverges from root ({root}); "
        "the wheel would ship a stale manifest")
    assert py == root, (
        f"pyproject ({py}) diverges from root ({root})")


def test_requires_hermes_is_a_real_hermes_floor():
    """Both manifests declare the official requires_hermes host floor, at
    least 0.23.6, not the plugin's own release lane."""
    for rel in ("plugin.yaml", "src/hermes_mobile_plugin/plugin.yaml"):
        text = (ROOT / rel).read_text()
        m = re.search(r'^requires_hermes:\s*"?([^"\s]+)"?', text, re.M)
        assert m, f"{rel} has no requires_hermes"
        floor = m.group(1)
        fm = re.match(r'^>=(\d+)\.(\d+)\.(\d+)$', floor)
        assert fm, f"requires_hermes {floor!r} is not >=X.Y.Z"
        assert tuple(int(x) for x in fm.groups()) >= (0, 23, 6)
        assert floor != _yaml_version(text)
        assert "hermes_min_version" not in text
