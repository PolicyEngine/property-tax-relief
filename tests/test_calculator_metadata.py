"""Rebuild the calculator's variable snapshot from API v2's catalog answer."""

import hashlib
import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "build_calculator_metadata", ROOT / "scripts/build_calculator_metadata.py"
)
assert SPEC is not None and SPEC.loader is not None
BUILD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUILD)

VARIABLES_ADDRESS = (
    "https://www.policyengine.org/api/metadata/v2/model-catalog/variables"
    "?country_id=us"
)


def catalog_variable(name, **fields):
    """One variable as API v2's /v2/model-catalog/variables lists it."""
    variable = {
        "id": "00000000-0000-0000-0000-000000000000",
        "name": name,
        "label": name.replace("_", " ").capitalize(),
        "entity": "person",
        "description": None,
        "data_type": "float",
        "possible_values": None,
        "default_value": 0,
        "adds": None,
        "subtracts": None,
        "is_input_variable": False,
        "hidden_input": False,
        "module_name": f"gov.{name}",
        "adds_parameter_path": None,
        "subtracts_parameter_path": None,
        "enum_values": None,
        "unit": None,
        "definition_period": "year",
    }
    variable.update(fields)
    return variable


def catalog_variable_from_snapshot(entry):
    """The catalog variable whose snapshot entry is ``entry``."""
    choices = entry.get("possibleValues")
    return catalog_variable(
        entry["name"],
        entity=entry["entity"],
        data_type=entry["valueType"],
        possible_values=(
            None if choices is None else [choice["value"] for choice in choices]
        ),
        enum_values=choices,
        unit=entry["unit"],
        definition_period=entry["definitionPeriod"],
        is_input_variable=entry["isInputVariable"],
    )


def write_answer(directory, file_name, result):
    """Save an answer the way the website sends it, and return its path."""
    answer_path = directory / file_name
    answer_path.write_text(
        json.dumps({"status": "ok", "message": None, "result": result})
    )
    return answer_path


@pytest.fixture
def scratch_root(tmp_path):
    """A copy of the calculator's data folder, so the build can overwrite it."""
    calculator = tmp_path / "data/calculator"
    calculator.mkdir(parents=True)
    for file_name in ("contracts.json", "model-metadata.json"):
        shutil.copy(ROOT / "data/calculator" / file_name, calculator / file_name)
    return tmp_path


@pytest.fixture
def committed_snapshot():
    return json.loads((ROOT / "data/calculator/model-metadata.json").read_text())


def saved_answers(directory, snapshot, *, catalog_format=2, model_version=None):
    """Save /api/metadata/us and the catalog's variables for ``snapshot``."""
    metadata_path = write_answer(
        directory,
        "metadata-us.json",
        {"version": model_version or snapshot["modelVersion"], "variables": {}},
    )
    variables = [
        catalog_variable_from_snapshot(entry)
        for entry in snapshot["variables"].values()
    ]
    variables.append(catalog_variable("unrelated_variable"))
    variables_path = write_answer(
        directory,
        "catalog-variables.json",
        {
            "policyengine_version": "6.19.0",
            "catalog_format": catalog_format,
            "variables": sorted(variables, key=lambda variable: variable["name"]),
            "part_parameter_values": {},
        },
    )
    return metadata_path, variables_path


def test_snapshot_variable_gives_catalog_fields_the_snapshot_names():
    number = catalog_variable(
        "rent",
        is_input_variable=True,
        unit="currency-USD",
    )
    yes_or_no = catalog_variable(
        "is_tax_unit_head",
        data_type="bool",
        default_value=False,
    )
    choices = [
        {"value": "SINGLE", "label": "Single"},
        {"value": "JOINT", "label": "Joint"},
    ]
    list_of_choices = catalog_variable(
        "filing_status",
        entity="tax_unit",
        data_type="Enum",
        possible_values=["SINGLE", "JOINT"],
        enum_values=choices,
        default_value="SINGLE",
    )

    assert BUILD.snapshot_variable(number) == {
        "entity": "person",
        "valueType": "float",
        "definitionPeriod": "year",
        "name": "rent",
        "unit": "currency-USD",
        "isInputVariable": True,
    }
    assert BUILD.snapshot_variable(yes_or_no) == {
        "entity": "person",
        "valueType": "bool",
        "definitionPeriod": "year",
        "name": "is_tax_unit_head",
        "unit": None,
        "isInputVariable": False,
    }
    assert BUILD.snapshot_variable(list_of_choices) == {
        "entity": "tax_unit",
        "valueType": "Enum",
        "definitionPeriod": "year",
        "name": "filing_status",
        "unit": None,
        "isInputVariable": False,
        "possibleValues": choices,
    }


def test_snapshot_variable_names_a_variable_with_choices_enum():
    variable = catalog_variable(
        "state_code",
        entity="household",
        data_type="str",
        possible_values=["AL"],
        enum_values=[{"value": "AL", "label": "AL"}],
    )

    entry = BUILD.snapshot_variable(variable)

    assert entry["valueType"] == "Enum"
    assert entry["possibleValues"] == [{"value": "AL", "label": "AL"}]


def test_main_rebuilds_the_committed_snapshot_from_the_catalog(
    tmp_path, scratch_root, committed_snapshot
):
    metadata_path, variables_path = saved_answers(tmp_path, committed_snapshot)

    BUILD.main(
        [str(metadata_path), str(variables_path), "2026-12-22T00:00:00Z"],
        root=scratch_root,
    )

    rebuilt = json.loads(
        (scratch_root / "data/calculator/model-metadata.json").read_text()
    )
    assert rebuilt == {
        "source": VARIABLES_ADDRESS,
        "checkedAt": "2026-12-22T00:00:00Z",
        "modelVersion": committed_snapshot["modelVersion"],
        "sourceSha256": hashlib.sha256(variables_path.read_bytes()).hexdigest(),
        "variables": committed_snapshot["variables"],
    }
    assert list(rebuilt["variables"]) == sorted(committed_snapshot["variables"])


@pytest.mark.parametrize("catalog_format", [None, 1])
def test_main_refuses_a_catalog_before_format_2(
    tmp_path, scratch_root, committed_snapshot, catalog_format
):
    metadata_path, variables_path = saved_answers(
        tmp_path, committed_snapshot, catalog_format=catalog_format
    )
    snapshot_path = scratch_root / "data/calculator/model-metadata.json"
    before = snapshot_path.read_bytes()

    with pytest.raises(ValueError, match="catalog format"):
        BUILD.main(
            [str(metadata_path), str(variables_path), "2026-12-22T00:00:00Z"],
            root=scratch_root,
        )

    assert snapshot_path.read_bytes() == before


def test_main_refuses_another_model_version(
    tmp_path, scratch_root, committed_snapshot
):
    metadata_path, variables_path = saved_answers(
        tmp_path, committed_snapshot, model_version="9.9.9"
    )

    with pytest.raises(ValueError, match="contract audit"):
        BUILD.main(
            [str(metadata_path), str(variables_path), "2026-12-22T00:00:00Z"],
            root=scratch_root,
        )


def test_main_names_variables_the_catalog_lacks(
    tmp_path, scratch_root, committed_snapshot
):
    partial = dict(committed_snapshot)
    partial["variables"] = {
        name: entry
        for name, entry in committed_snapshot["variables"].items()
        if name != "filing_status"
    }
    metadata_path, variables_path = saved_answers(tmp_path, partial)

    with pytest.raises(ValueError, match="filing_status"):
        BUILD.main(
            [str(metadata_path), str(variables_path), "2026-12-22T00:00:00Z"],
            root=scratch_root,
        )
