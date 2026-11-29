"""Loopback preview for four pinned 2025 PolicyEngine-US household rules."""

import argparse
import importlib.metadata
import inspect
import json
import logging
import math
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from assemble_model import (
    COUNTRY_SOURCE_SHA256,
    OVERLAYS,
    PINNED_PROVENANCE,
    country_file_hashes,
    country_source_digest,
    is_overlay_model_file,
    sha256,
)

CONTRACTS = (
    Path(__file__).resolve().parents[2] / "data/calculator/candidates/contracts.json"
)
LOGGER = logging.getLogger(__name__)
YEAR = "2025"
SAFE_JSON_INTEGER = 2**53 - 1
ENTITIES = {
    "person": ("people", "claimant"),
    "family": ("families", "family"),
    "marital_unit": ("marital_units", "marital_unit"),
    "tax_unit": ("tax_units", "tax_unit"),
    "spm_unit": ("spm_units", "spm_unit"),
    "household": ("households", "household"),
}
FIXED = {
    "is_tax_unit_head": ("person", True),
    "is_tax_unit_spouse": ("person", False),
    "is_tax_unit_dependent": ("person", False),
    "filing_status": ("tax_unit", "SINGLE"),
    "cohabitating_spouses": ("tax_unit", False),
}
INPUT_TYPES = {
    "boolean": {"bool"},
    "integer": {"int"},
    "money": {"float"},
    "number": {"float"},
    "select": {"Enum", "str"},
}
STATE_OUTPUTS = {
    "MN": {"mn_property_tax_deduction": float},
    "RI": {"ri_property_tax_credit": float},
    "VT": {"vt_renter_credit": float},
    "WA": {
        "wa_pte_additional_regular_tax_exempt_assessed_value": float,
        "wa_pte_reported_tier": int,
    },
}


class InvalidHousehold(ValueError):
    """The request is outside the four candidate contracts."""


def verify_source(provenance, model_source):
    if any(provenance.get(key) != value for key, value in PINNED_PROVENANCE.items()):
        raise RuntimeError("Candidate provenance differs from the pinned model")
    file_hashes = country_file_hashes(model_source)
    if (
        provenance.get("countrySourceSha256") != COUNTRY_SOURCE_SHA256
        or country_source_digest(file_hashes) != COUNTRY_SOURCE_SHA256
    ):
        raise RuntimeError("Candidate country source differs from the pinned digest")
    for path, evidence in provenance["overlayFiles"].items():
        if (
            not any(
                evidence["revision"] == revision and is_overlay_model_file(path, state)
                for state, revision in OVERLAYS.items()
            )
            or evidence["status"] not in {"A", "M"}
            or file_hashes.get(path) != evidence["sha256"]
        ):
            raise RuntimeError(f"Candidate overlay evidence differs at {path}")
    return file_hashes


def contract_inputs(contracts):
    inputs_by_state = {}
    for contract in contracts:
        state = contract["state"]
        extra = contract.get("supplementalOutputs", [])
        outputs = {contract["modelVariable"], *(item["variable"] for item in extra)}
        if (
            state in inputs_by_state
            or state not in STATE_OUTPUTS
            or contract["year"] != int(YEAR)
            or contract["entity"] != "tax_unit"
            or any(item["entity"] != "tax_unit" for item in extra)
            or outputs != STATE_OUTPUTS[state].keys()
        ):
            raise RuntimeError(f"Unexpected candidate contract for {state}")
        fields = {field["variable"]: field for field in contract["inputs"]}
        if len(fields) != len(contract["inputs"]) or fields.keys() & (
            FIXED.keys() | outputs | {"state_code"}
        ):
            raise RuntimeError(f"Duplicate or reserved candidate input for {state}")
        inputs_by_state[state] = fields
    if inputs_by_state.keys() != STATE_OUTPUTS.keys():
        raise RuntimeError("Candidate contracts must define all preview states")
    return inputs_by_state


def validate_declarations(inputs_by_state, variables):
    for fields in inputs_by_state.values():
        for name, field in fields.items():
            declared = variables[name]
            kind = field["kind"]
            if (
                declared["valueType"] not in INPUT_TYPES.get(kind, ())
                or field.get("period", int(YEAR)) != int(YEAR)
                or (kind == "money" and declared["unit"] != "currency-USD")
            ):
                raise RuntimeError(f"Unexpected candidate contract input for {name}")
            if kind == "select":
                options = {option["value"] for option in field["options"]}
                allowed = {value["value"] for value in declared["possibleValues"]}
                if not options or not options <= allowed:
                    raise RuntimeError(f"Unexpected candidate options for {name}")
            elif kind != "boolean":
                minimum = field.get("minimum", -SAFE_JSON_INTEGER)
                maximum = field.get("maximum", SAFE_JSON_INTEGER)
                if (
                    type(minimum) not in (int, float)
                    or type(maximum) not in (int, float)
                    or not -SAFE_JSON_INTEGER <= minimum <= maximum <= SAFE_JSON_INTEGER
                ):
                    raise RuntimeError(f"Unexpected candidate bounds for {name}")


def load_model(directory):
    model_source = directory / "model-source"
    provenance = json.loads((directory / "model-source-provenance.json").read_text())
    file_hashes = verify_source(provenance, model_source)
    contract_bytes = CONTRACTS.read_bytes()
    inputs_by_state = contract_inputs(json.loads(contract_bytes))
    for package, key in (
        ("policyengine-core", "coreVersion"),
        ("spm-calculator", "spmVersion"),
    ):
        if importlib.metadata.version(package) != provenance[key]:
            raise RuntimeError(f"Unexpected installed version of {package}")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(model_source))
    import policyengine_us
    from policyengine_us.system import system
    from policyengine_us.tools.geography.county_helpers import load_county_fips_dataset

    if (
        Path(policyengine_us.__file__).resolve()
        != model_source / "policyengine_us/__init__.py"
    ):
        raise RuntimeError("The interpreter did not load the isolated US model")
    counties = load_county_fips_dataset()
    washington = counties.loc[counties["state"] == "WA", ["county_fips", "county_name"]]
    washington_names = dict(zip(washington["county_fips"], washington["county_name"]))
    if len(washington_names) != 39 or any(
        type(fips) is not str or not fips.startswith("53") or len(fips) != 5
        for fips in washington_names
    ):
        raise RuntimeError("Could not verify the 39 Washington county FIPS codes")

    addresses = {name: entity for name, (entity, _) in FIXED.items()}
    addresses["state_code"] = "household"
    for inputs in inputs_by_state.values():
        for name, field in inputs.items():
            entity = field["entity"]
            if addresses.setdefault(name, entity) != entity:
                raise RuntimeError(f"Conflicting entity declarations for {name}")
    for state_outputs in STATE_OUTPUTS.values():
        for name, expected_type in state_outputs.items():
            addresses[name] = "tax_unit"
            if system.get_variable(name).value_type is not expected_type:
                raise RuntimeError(f"Unexpected output type for {name}")

    metadata = {
        **provenance,
        "contractsSha256": sha256(contract_bytes),
        "year": int(YEAR),
        "variables": {},
        "sourceFileHashes": {},
        "variableSourceFiles": {},
    }
    for name, entity in sorted(addresses.items()):
        variable = system.get_variable(name)
        if variable.entity.key != entity or variable.definition_period != "year":
            raise RuntimeError(f"Unexpected model declaration for {name}")
        file = Path(inspect.getsourcefile(type(variable))).resolve()
        path = file.relative_to(model_source).as_posix()
        relative = path.removeprefix("policyengine_us/")
        metadata["sourceFileHashes"][relative] = file_hashes[path]
        metadata["variableSourceFiles"][name] = relative
        declaration = {
            "entity": variable.entity.key,
            "definitionPeriod": variable.definition_period,
            "valueType": variable.value_type.__name__,
            "unit": variable.unit,
        }
        possible_values = getattr(variable, "possible_values", None)
        if possible_values is not None:
            declaration["possibleValues"] = [
                {"label": member.value, "value": member.name}
                for member in possible_values
            ]
        if name == "county_fips":
            declaration["possibleValues"] = [
                {"label": label, "value": value}
                for value, label in sorted(washington_names.items())
            ]
            declaration["possibleValuesScope"] = "Washington preview county allowlist"
        metadata["variables"][name] = declaration
    for path, entry in provenance["overlayFiles"].items():
        metadata["sourceFileHashes"][path.removeprefix("policyengine_us/")] = entry[
            "sha256"
        ]
    validate_declarations(inputs_by_state, metadata["variables"])
    return PreviewModel(policyengine_us.Simulation, metadata, inputs_by_state)


def same_type_and_value(value, expected):
    return type(value) is type(expected) and value == expected


def valid_input(field, value):
    kind = field["kind"]
    if kind == "boolean":
        return type(value) is bool
    if kind == "select":
        return type(value) is str and any(
            value == option["value"] for option in field["options"]
        )
    numeric_types = (int,) if kind == "integer" else (int, float)
    return type(value) in numeric_types and field.get(
        "minimum", -SAFE_JSON_INTEGER
    ) <= value <= field.get("maximum", SAFE_JSON_INTEGER)


class PreviewModel:
    def __init__(self, simulate, metadata, inputs_by_state):
        self.simulate = simulate
        self.metadata = metadata
        self.inputs_by_state = inputs_by_state

    def validate(self, payload):
        if (
            type(payload) is not dict
            or set(payload) != {"country", "household"}
            or payload["country"] != "us"
        ):
            raise InvalidHousehold("Expected a US household request")
        raw = payload["household"]
        if type(raw) is not dict or set(raw) != {
            plural for plural, _ in ENTITIES.values()
        }:
            raise InvalidHousehold("Expected the six single-member household entities")

        facts = {}
        for entity, (plural, member) in ENTITIES.items():
            group = raw[plural]
            if (
                type(group) is not dict
                or set(group) != {member}
                or type(group[member]) is not dict
            ):
                raise InvalidHousehold(
                    "Each group must use the calculator’s single-member schema"
                )
            fields = group[member]
            if entity != "person" and fields.get("members") != ["claimant"]:
                raise InvalidHousehold("Each group must contain only the claimant")
            for name, periods in fields.items():
                if name == "members" and entity != "person":
                    continue
                if type(periods) is not dict or set(periods) != {YEAR} or name in facts:
                    raise InvalidHousehold("Each variable must appear once for 2025")
                facts[name] = (entity, periods[YEAR])

        state_entity, state = facts.pop("state_code", (None, None))
        if (
            state_entity != "household"
            or type(state) is not str
            or state not in self.inputs_by_state
        ):
            raise InvalidHousehold(
                "This preview serves only Minnesota, Rhode Island, Vermont and Washington"
            )
        for name, (entity, expected) in FIXED.items():
            sent_entity, value = facts.pop(name, (None, None))
            if sent_entity != entity or not same_type_and_value(value, expected):
                raise InvalidHousehold(f"Unexpected single-filer value for {name}")
        for name, field in self.inputs_by_state[state].items():
            entity, value = facts.pop(name, (None, None))
            if entity != field["entity"] or not valid_input(field, value):
                raise InvalidHousehold(f"Invalid or missing candidate input {name}")
        if (
            not facts
            or not facts.keys() <= STATE_OUTPUTS[state].keys()
            or any(
                entity != "tax_unit" or value is not None
                for entity, value in facts.values()
            )
        ):
            raise InvalidHousehold(
                "Request only the declared candidate outputs as null"
            )
        return raw, STATE_OUTPUTS[state], list(facts)

    def calculate(self, payload):
        household, types, outputs = self.validate(payload)
        simulation = self.simulate(situation=household)
        for name in outputs:
            array = simulation.calculate(name, period=YEAR)
            if len(array) != 1 or not math.isfinite(array[0]):
                raise RuntimeError(f"Candidate output {name} is not a finite scalar")
            household["tax_units"]["tax_unit"][name][YEAR] = types[name](array[0])
        return household


class CandidateHandler(BaseHTTPRequestHandler):
    timeout = 15

    def send_json(self, status, payload):
        body = json.dumps(payload, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if status == 200 and self.command == "POST":
            self.send_header("X-Candidate-Metadata-Sha256", self.server.metadata_hash)
        self.end_headers()
        self.wfile.write(body)

    def allow_local_request(self):
        return self.headers.get(
            "Host"
        ) == f"127.0.0.1:{self.server.server_port}" and not self.headers.get("Origin")

    def do_GET(self):
        if not self.allow_local_request():
            return self.send_json(
                403, {"status": "error", "message": "Loopback requests only"}
            )
        if self.path == "/health":
            return self.send_json(
                200,
                {
                    "status": "ok",
                    "modelVersion": self.server.preview.metadata["modelVersion"],
                },
            )
        if self.path == "/metadata":
            return self.send_json(
                200, {"status": "ok", "result": self.server.preview.metadata}
            )
        return self.send_json(404, {"status": "error"})

    def do_POST(self):
        if not self.allow_local_request():
            return self.send_json(
                403, {"status": "error", "message": "Loopback requests only"}
            )
        if self.path != "/calculate":
            return self.send_json(404, {"status": "error"})
        if self.headers.get_content_type() != "application/json" or self.headers.get(
            "Transfer-Encoding"
        ):
            return self.send_json(
                415, {"status": "error", "message": "Expected plain JSON"}
            )
        lengths = self.headers.get_all("Content-Length", [])
        length = lengths[0] if len(lengths) == 1 else ""
        if (
            not length.isascii()
            or not length.isdecimal()
            or len(length) > 5
            or not 0 < int(length) <= 16_384
        ):
            return self.send_json(
                400, {"status": "error", "message": "Invalid request size"}
            )
        try:
            body = self.rfile.read(int(length))
            if len(body) != int(length):
                raise InvalidHousehold("Incomplete request")
            payload = json.loads(body)
        except TimeoutError:
            return self.send_json(
                408, {"status": "error", "message": "Request timed out"}
            )
        except (
            InvalidHousehold,
            ValueError,
            UnicodeDecodeError,
            RecursionError,
        ) as error:
            return self.send_json(400, {"status": "error", "message": str(error)})
        try:
            result = self.server.preview.calculate(payload)
        except InvalidHousehold as error:
            return self.send_json(400, {"status": "error", "message": str(error)})
        except Exception:
            LOGGER.exception("Candidate household calculation failed")
            return self.send_json(
                500, {"status": "error", "message": "Candidate calculation failed"}
            )
        self.send_json(200, {"status": "ok", "result": result})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=3090)
    parser.add_argument("--metadata-only", action="store_true")
    args = parser.parse_args()
    directory = Path(os.environ["PROPERTY_TAX_CANDIDATE_DIR"]).resolve()
    preview = load_model(directory)
    metadata_bytes = (
        json.dumps(preview.metadata, indent=2, sort_keys=True, allow_nan=False) + "\n"
    ).encode()
    (directory / "runtime-metadata.json").write_bytes(metadata_bytes)
    if not args.metadata_only:
        with HTTPServer(("127.0.0.1", args.port), CandidateHandler) as server:
            server.preview = preview
            server.metadata_hash = sha256(metadata_bytes)
            print(
                f"Candidate PolicyEngine model ready at http://127.0.0.1:{args.port}",
                flush=True,
            )
            server.serve_forever()


if __name__ == "__main__":
    main()
