"""Verify candidate request and provenance checks without loading a model."""

import importlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts/candidate_model"))
    return importlib.import_module("candidate_runtime")


def test_candidate_inputs_follow_reviewed_contracts(runtime):
    contracts = json.loads(runtime.CONTRACTS.read_bytes())
    inputs_by_state = runtime.contract_inputs(contracts)
    for contract in contracts:
        for field in contract["inputs"]:
            received = inputs_by_state[contract["state"]]
            assert received[field["variable"]] == field

    washington = next(contract for contract in contracts if contract["state"] == "WA")
    fips = next(
        field for field in washington["inputs"] if field["variable"] == "county_fips"
    )
    fips["options"] = [{"value": "53001", "label": "Adams"}]
    comparable = runtime.contract_inputs(contracts)["WA"]["county_fips"]
    assert runtime.valid_input(comparable, "53001")
    assert not runtime.valid_input(comparable, "53033")


@pytest.mark.parametrize(
    "value", [-1, 13, 1.0, True, float("nan"), float("inf"), "1", None]
)
def test_candidate_integer_inputs_reject_wrong_types_and_bounds(runtime, value):
    contracts = json.loads(runtime.CONTRACTS.read_bytes())
    field = runtime.contract_inputs(contracts)["VT"]["vt_renter_credit_months_rented"]
    assert all(runtime.valid_input(field, valid) for valid in range(13))
    assert not runtime.valid_input(field, value)


@pytest.mark.parametrize(
    "tamper", ["base-content", "new-file", "base-tree", "overlay-revision"]
)
def test_pinned_country_source_rejects_tampering(
    runtime, monkeypatch, tmp_path, tamper
):
    model_source = tmp_path / "model-source"
    base = model_source / "policyengine_us/variables/base.py"
    overlay = model_source / "policyengine_us/variables/gov/states/wa/preview.py"
    overlay.parent.mkdir(parents=True)
    base.write_text("base\n")
    overlay.write_text("overlay\n")
    files = runtime.country_file_hashes(model_source)
    digest = runtime.country_source_digest(files)
    monkeypatch.setattr(runtime, "COUNTRY_SOURCE_SHA256", digest)
    path = overlay.relative_to(model_source).as_posix()
    provenance = {
        **deepcopy(runtime.PINNED_PROVENANCE),
        "countrySourceSha256": digest,
        "overlayFiles": {
            path: {
                "revision": runtime.OVERLAYS["wa"],
                "status": "A",
                "sha256": files[path],
            }
        },
    }
    assert runtime.verify_source(provenance, model_source) == files

    if tamper == "base-content":
        base.write_text("changed\n")
    elif tamper == "new-file":
        (base.parent / "untracked.py").write_text("new\n")
    elif tamper == "base-tree":
        provenance["baseCountryTree"] = "other"
    elif tamper == "overlay-revision":
        provenance["overlayFiles"][path]["revision"] = runtime.OVERLAYS["vt"]
    with pytest.raises(RuntimeError, match="Candidate .* differs"):
        runtime.verify_source(provenance, model_source)
