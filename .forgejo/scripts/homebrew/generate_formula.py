from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path


def load_tap_module():
    root = Path(__file__).resolve().parents[3]
    path = root / "scripts" / "update_homebrew_tap.py"
    spec = importlib.util.spec_from_file_location("update_homebrew_tap", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


try:
    tap = load_tap_module()
except Exception as error:
    print(f"error: cannot load update_homebrew_tap.py: {error}", file=sys.stderr)
    raise SystemExit(1) from error

DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
EXPECTED_ASSETS = frozenset(tap.MANIFEST_ASSETS) | {"SHA256SUMS"}
FORMULA_PATH = Path("Formula/fj.rb")


class SnapshotError(Exception):
    pass


def validate_release(release: object, tag: str) -> dict[str, str]:
    version, _ = tap.parse_tag(tag)
    if not isinstance(release, dict):
        raise SnapshotError("release metadata must be a JSON object")
    if release.get("tag_name") != tag:
        raise SnapshotError(
            f"release tag {release.get('tag_name')!r} does not match requested tag {tag!r}"
        )
    if release.get("draft") is not False:
        raise SnapshotError(f"release {tag} is a draft or has no draft flag")
    if release.get("prerelease") is not False:
        raise SnapshotError(f"release {tag} is a prerelease or has no prerelease flag")

    assets = release.get("assets")
    if not isinstance(assets, list):
        raise SnapshotError(f"release {tag} has no asset list")
    by_name: dict[str, dict] = {}
    for asset in assets:
        if not isinstance(asset, dict):
            raise SnapshotError(f"release {tag} contains a malformed asset")
        name = asset.get("name")
        if not isinstance(name, str) or not name:
            raise SnapshotError(f"release {tag} contains an unnamed asset")
        if name in by_name:
            raise SnapshotError(f"duplicate release asset: {name}")
        by_name[name] = asset

    names = set(by_name)
    if names != EXPECTED_ASSETS:
        details = []
        missing = sorted(EXPECTED_ASSETS - names)
        unexpected = sorted(names - EXPECTED_ASSETS)
        if missing:
            details.append("missing " + ", ".join(missing))
        if unexpected:
            details.append("unexpected " + ", ".join(unexpected))
        raise SnapshotError("release assets do not match the expected set (" + "; ".join(details) + ")")

    digests: dict[str, str] = {}
    for name in sorted(EXPECTED_ASSETS):
        asset = by_name[name]
        if asset.get("state") != "uploaded":
            raise SnapshotError(
                f"release asset {name} is not uploaded: {asset.get('state')!r}"
            )
        digest = asset.get("digest")
        match = DIGEST_RE.fullmatch(digest if isinstance(digest, str) else "")
        if not match:
            raise SnapshotError(f"release asset {name} has no sha256 digest: {digest!r}")
        expected_url = f"{tap.DOWNLOAD_URL_PREFIX}{tag}/{name}"
        if asset.get("browser_download_url") != expected_url:
            raise SnapshotError(
                f"release asset {name} has unexpected download URL: "
                f"{asset.get('browser_download_url')!r}"
            )
        if name in tap.FORMULA_ASSETS:
            digests[name] = match.group(1)
    return digests


def generate(tag: str, release_json: Path, tap_dir: Path, overwrite: bool) -> str:
    version, target = tap.parse_tag(tag)
    try:
        release = json.loads(release_json.read_text(encoding="utf-8"))
    except OSError as error:
        raise SnapshotError(f"cannot read {release_json}: {error}") from error
    except json.JSONDecodeError as error:
        raise SnapshotError(f"invalid JSON in {release_json}: {error}") from error

    digests = validate_release(release, tag)

    formula_path = tap_dir / FORMULA_PATH
    if not formula_path.is_file():
        raise SnapshotError(f"formula not found in tap snapshot: {formula_path}")
    original = formula_path.read_text(encoding="utf-8")
    state = tap.validate_formula(original)
    existing = tap.parse_version(state.version)
    if target < existing:
        raise tap.UpdateError(
            f"refusing to downgrade the formula from {state.version} to {version}"
        )

    updated = tap.render_formula(state, version, tag, digests)
    if updated == original:
        return f"formula already at {state.version}; no change"
    if target == existing and not overwrite:
        raise SnapshotError(
            f"refusing same-version formula change for {version} without "
            "OVERWRITE_RELEASE=true"
        )
    tap.write_text_atomic(formula_path, updated)
    return f"updated formula to {version}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render the fj Homebrew formula from a release snapshot."
    )
    parser.add_argument("--tag", required=True, help="release tag like v0.7.0-cloudiful.2")
    parser.add_argument(
        "--release-json", required=True, type=Path, help="path to the snapshot release.json"
    )
    parser.add_argument(
        "--tap", required=True, type=Path, help="tap snapshot directory containing Formula/fj.rb"
    )
    args = parser.parse_args(argv)

    overwrite = os.environ.get("OVERWRITE_RELEASE", "").strip().lower() in ("true", "1")
    try:
        message = generate(args.tag, args.release_json, args.tap, overwrite)
    except (SnapshotError, tap.UpdateError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
