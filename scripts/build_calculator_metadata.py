"""Build the calculator's variable snapshot from two saved website answers.

Run it by hand when the calculator is checked against a new model version:

    uv run python scripts/build_calculator_metadata.py \
        <metadata answer> <variables answer> <checked at>

- ``<metadata answer>`` is a saved answer of
  ``https://www.policyengine.org/api/metadata/us``. Its ``result.version`` is
  the policyengine-us version API v1 is deployed with.
- ``<variables answer>`` is a saved answer of ``VARIABLES_ADDRESS``: API v2's
  ``/v2/model-catalog/variables`` answer for that deployment, unchanged.
- ``<checked at>`` is the time both answers were saved, as an ISO 8601 text.

Save both answers at the same time. The script stops unless the model
version is ``metadataVersion`` in ``data/calculator/contracts.json``, so a new
model version needs another check of the calculator's contracts first. It
writes ``data/calculator/model-metadata.json``, whose ``sourceSha256`` is the
SHA-256 hash of the variables answer's bytes. Set ``metadataSha256`` in
``contracts.json`` to that hash: ``loadCalculatorContracts`` in
``lib/calculatorData.ts`` refuses a snapshot whose hash differs.
"""

import hashlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VARIABLES_ADDRESS = (
    "https://www.policyengine.org/api/metadata/v2/model-catalog/variables?country_id=us"
)
# Catalog format 2 adds the unit, definition period, input flag and choices
# that the snapshot holds; older catalog versions leave them null.
MINIMUM_CATALOG_FORMAT = 2
HOUSEHOLD_VARIABLES = (
    "state_code",
    "filing_status",
    "is_tax_unit_head",
    "is_tax_unit_spouse",
    "is_tax_unit_dependent",
    "cohabitating_spouses",
)


def snapshot_variable(variable: dict) -> dict:
    """Give one API v2 catalog variable the snapshot's field names.

    A variable with a list of choices (``enum_values``) is an ``Enum`` and
    keeps its choices as ``possibleValues``; any other variable has no
    ``possibleValues``.
    """
    choices = variable["enum_values"]
    entry = {
        "entity": variable["entity"],
        "valueType": "Enum" if choices is not None else variable["data_type"],
        "definitionPeriod": variable["definition_period"],
        "name": variable["name"],
        "unit": variable["unit"],
        "isInputVariable": variable["is_input_variable"],
    }
    if choices is not None:
        entry["possibleValues"] = choices
    return entry


def read_answer(raw: bytes, description: str) -> dict:
    """Return a saved website answer's ``result``, if the request succeeded."""
    answer = json.loads(raw)
    if answer.get("status") != "ok":
        raise ValueError(f"{description} response did not succeed")
    return answer["result"]


def main(arguments: Sequence[str], root: Path = ROOT) -> None:
    metadata_path, variables_path, checked_at = arguments
    model_version = read_answer(Path(metadata_path).read_bytes(), "Metadata")["version"]
    variables_raw = Path(variables_path).read_bytes()
    catalog = read_answer(variables_raw, "Variables")
    catalog_format = catalog["catalog_format"]
    if catalog_format is None or catalog_format < MINIMUM_CATALOG_FORMAT:
        raise ValueError(
            f"Variables response predates catalog format {MINIMUM_CATALOG_FORMAT}"
        )
    contracts = json.loads((root / "data/calculator/contracts.json").read_text())
    if model_version != contracts["metadataVersion"]:
        raise ValueError("New model release requires another contract audit")
    names = set(HOUSEHOLD_VARIABLES)
    for contract in contracts["contracts"]:
        names.add(contract["modelVariable"])
        names.update(field["variable"] for field in contract["inputs"])
    variables = {variable["name"]: variable for variable in catalog["variables"]}
    missing = sorted(names - variables.keys())
    if missing:
        raise ValueError(f"Variables response lacks {', '.join(missing)}")
    snapshot = {
        "source": VARIABLES_ADDRESS,
        "checkedAt": checked_at,
        "modelVersion": model_version,
        "sourceSha256": hashlib.sha256(variables_raw).hexdigest(),
        "variables": {
            name: snapshot_variable(variables[name]) for name in sorted(names)
        },
    }
    (root / "data/calculator/model-metadata.json").write_text(
        json.dumps(snapshot, indent=2) + "\n"
    )


if __name__ == "__main__":
    main(sys.argv[1:])
