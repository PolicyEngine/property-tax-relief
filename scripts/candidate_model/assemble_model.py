"""Assemble a local candidate from immutable Git objects without editing the repo."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

BASE = "d1e89b3585c4b3ae87b9ae263000aef173a246e7"
BASE_TREE = "efac84b29b4ce6138f600beceeda927da9dbc84e"
BASE_VERSION = "2.145.3"
OVERLAYS = {
    "ri": "a7d375ca2c5590cc7791d8c8baa1ea9759864495",
    "vt": "c817a3f15982b070f2d7d7b1d0f27dcbc9f339b5",
    "wa": "af67c293a0cc7dcc328009ffe5d9ea25abeb05fc",
}
MODEL_VERSION = "2.145.3+preview.d1e89b3.a7d375c.c817a3f.af67c29"
COUNTRY_SOURCE_SHA256 = (
    "7b0365e01a4919b1fd200f5cd52616b808dfa452e067a21d65c4768791603148"
)
PINNED_PROVENANCE = {
    "modelVersion": MODEL_VERSION,
    "baseRevision": BASE,
    "baseCountryTree": BASE_TREE,
    "baseVersion": BASE_VERSION,
    "coreVersion": "3.36.0",
    "spmVersion": "1.1.0",
    "overlayRevisions": OVERLAYS,
}
OVERLAY_SOURCE_RECORDS = {
    "vt": {
        "source_conflicts/candidates.yaml",
        "source_conflicts/sources/us-vt/2025-renter-credit-calculator-cells.json",
    }
}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def country_file_hashes(model_source):
    country = model_source / "policyengine_us"
    if not country.is_dir() or country.is_symlink():
        raise RuntimeError("Expected an assembled PolicyEngine US country package")
    files = {}
    for path in country.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise RuntimeError(f"Unexpected file type in assembled model at {path}")
        if path.is_file():
            files[path.relative_to(model_source).as_posix()] = sha256(path.read_bytes())
    return files


def country_source_digest(files):
    entries = [f"{path}\0{files[path]}\n" for path in sorted(files)]
    return sha256("".join(entries).encode())


def is_overlay_model_file(path, state):
    return any(
        path.startswith(f"policyengine_us/{kind}/gov/states/{state}/")
        for kind in ("parameters", "variables")
    )


def is_overlay_evidence(path, state):
    test_prefix = f"policyengine_us/tests/policy/baseline/gov/states/{state}/"
    return (
        (path.startswith(test_prefix) and path.endswith(".yaml"))
        or (path.startswith(f"changelog.d/{state}-") and path.endswith(".md"))
        or path in OVERLAY_SOURCE_RECORDS.get(state, ())
    )


def assemble(repo, directory):
    def git(*arguments):
        return subprocess.check_output(["git", "-C", repo, *arguments])

    destination = directory / "model-source"
    if destination.exists():
        raise FileExistsError(f"Candidate source already exists at {destination}")
    base_tree = git("rev-parse", f"{BASE}:policyengine_us").decode().strip()
    project = tomllib.loads(git("show", f"{BASE}:pyproject.toml").decode())["project"]
    if base_tree != BASE_TREE or (project["name"], project["version"]) != (
        "policyengine-us",
        BASE_VERSION,
    ):
        raise RuntimeError("Pinned PolicyEngine US base identity differs from Git")
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        stage = Path(temporary) / "model-source"
        stage.mkdir()
        with subprocess.Popen(
            ["git", "-C", repo, "archive", BASE, "policyengine_us"],
            stdout=subprocess.PIPE,
        ) as archive:
            subprocess.run(
                ["tar", "-xf", "-", "-C", str(stage)], stdin=archive.stdout, check=True
            )
            archive.stdout.close()
            if archive.wait() != 0:
                raise RuntimeError("Could not export the pinned US model")

        overlay_files = {}
        for state, revision in OVERLAYS.items():
            parent = git("rev-parse", f"{revision}^").decode().strip()
            changes = (
                git(
                    "diff-tree",
                    "-r",
                    "--no-commit-id",
                    "--name-status",
                    "--no-renames",
                    parent,
                    revision,
                )
                .decode()
                .splitlines()
            )
            for change in changes:
                status, path = change.split("\t")
                if not is_overlay_model_file(path, state):
                    if is_overlay_evidence(path, state):
                        continue
                    raise RuntimeError(
                        f"Unexpected change outside {state} model: {path}"
                    )
                local = stage / path
                if status == "M":
                    parent_bytes = git("show", f"{parent}:{path}")
                    if local.read_bytes() != parent_bytes:
                        raise RuntimeError(
                            f"Base diverges from the candidate parent at {path}"
                        )
                elif status != "A" or local.exists():
                    raise RuntimeError(f"Unexpected candidate change {change}")
                data = git("show", f"{revision}:{path}")
                local.parent.mkdir(parents=True, exist_ok=True)
                local.write_bytes(data)
                overlay_files[path] = {
                    "revision": revision,
                    "status": status,
                    "sha256": sha256(data),
                }
        country_source = country_source_digest(country_file_hashes(stage))
        if country_source != COUNTRY_SOURCE_SHA256:
            raise RuntimeError(
                "Assembled country source differs from the pinned digest"
            )
        shutil.move(stage, destination)

    provenance = {
        **PINNED_PROVENANCE,
        "countrySourceSha256": country_source,
        "overlayFiles": overlay_files,
    }
    (directory / "model-source-provenance.json").write_text(
        json.dumps(provenance, indent=2, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    assemble(sys.argv[1], Path(os.environ["PROPERTY_TAX_CANDIDATE_DIR"]).resolve())
