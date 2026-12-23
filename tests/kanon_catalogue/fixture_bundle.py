"""The committed minimal bundle, and copies of it that each break one rule.

A test copies the minimal fixture into its own temporary directory and edits that copy, so
every broken bundle differs from a valid one by exactly the edit the test shows.
"""

import hashlib
import shutil
from pathlib import Path

MINIMAL = Path(__file__).parent / "fixtures" / "minimal"


def minimal_copy(tmp_path: Path) -> Path:
    root = tmp_path / "bundle"
    shutil.copytree(MINIMAL, root)
    return root


def replace_in(root: Path, relative: str, old: str, new: str) -> None:
    """Replace the one occurrence of `old` in a file of the bundle."""
    path = root / relative
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, f"{old!r} must occur once in {relative}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def bundles_holding_a_null_character(tmp_path: Path) -> tuple[Path, Path]:
    """Two bundles that hold U+0000: one in a YAML text field, as an escape, and one in a
    snapshot, whose declared hash is right."""
    in_field = minimal_copy(tmp_path / "field")
    replace_in(in_field, "requirements/art2.yaml", '"Incident reporting"', r'"Incident\0reporting"')
    in_snapshot = minimal_copy(tmp_path / "snapshot")
    snapshot = in_snapshot / "snapshots/example-guidance.txt"
    old_sha256 = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    snapshot.write_bytes(snapshot.read_bytes() + b"A\x00B\n")
    new_sha256 = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    replace_in(in_snapshot, "sources/example-guidance.yaml", old_sha256, new_sha256)
    return in_field, in_snapshot


def add_layer_yy(root: Path) -> None:
    """A second national layer, YY, copied from XX, drawing on a national source of its own."""
    snapshots = root / "snapshots"
    shutil.copyfile(snapshots / "xx-example-law.txt", snapshots / "yy-example-law.txt")
    source = (root / "sources/xx-example-law.yaml").read_text(encoding="utf-8")
    (root / "sources/yy-example-law.yaml").write_text(
        source.replace("xx-", "yy-").replace("XX-", "YY-"), encoding="utf-8"
    )
    shutil.copytree(root / "national/xx", root / "national/yy")
    for path in sorted((root / "national/yy").rglob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        renamed = text.replace("XX", "YY").replace("xx:", "yy:").replace("xx-", "yy-")
        path.write_text(renamed, encoding="utf-8")


def two_example_bundle(tmp_path: Path) -> Path:
    """The minimal bundle with a second national layer, YY, and a second evidence example of
    the first requirement."""
    root = minimal_copy(tmp_path)
    add_layer_yy(root)
    path = root / "requirements/art1.yaml"
    text = path.read_text(encoding="utf-8")
    first = text[text.index("  - key: example:art1:ev-001") :]
    second = first.replace("ev-001", "ev-002").replace(
        "a register of systems with an owner named for each system", "a register of systems"
    )
    path.write_text(text.rstrip("\n") + "\n" + second, encoding="utf-8")
    return root


def without_layers(tmp_path: Path) -> Path:
    """The minimal bundle without its national layer and with a changed title, so that importing
    it replaces a draft of the minimal bundle and removes the draft's layer."""
    root = minimal_copy(tmp_path)
    shutil.rmtree(root / "national")
    replace_in(root, "requirements/art2.yaml", '"Incident reporting"', '"Reporting incidents"')
    return root


def layer_version_copy(tmp_path: Path, version: str) -> Path:
    """The minimal bundle with its XX layer renamed to `version`: a corrected layer of the same
    Member State on the same catalogue version."""
    root = minimal_copy(tmp_path)
    replace_in(root, "national/xx/layer.yaml", 'version: "0.1"', f'version: "{version}"')
    return root
