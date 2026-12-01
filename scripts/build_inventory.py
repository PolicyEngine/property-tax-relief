"""Assemble the national inventory and audit source-level model coverage.

This script computes inventory counts, not tax or benefit entitlements. A matching
model variable establishes implementation presence only. It never validates a
formula or converts a missing implementation into a zero benefit.
"""

from __future__ import annotations

import argparse
import ast
import importlib.metadata
import io
import json
import re
import subprocess
import tarfile
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE_CODES = {
    "AL",
    "AK",
    "AZ",
    "AR",
    "CA",
    "CO",
    "CT",
    "DE",
    "DC",
    "FL",
    "GA",
    "HI",
    "ID",
    "IL",
    "IN",
    "IA",
    "KS",
    "KY",
    "LA",
    "ME",
    "MD",
    "MA",
    "MI",
    "MN",
    "MS",
    "MO",
    "MT",
    "NE",
    "NV",
    "NH",
    "NJ",
    "NM",
    "NY",
    "NC",
    "ND",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VT",
    "VA",
    "WA",
    "WV",
    "WI",
    "WY",
}
CONTEXT_CATEGORIES = {
    "exemption",
    "deferral",
    "local-option",
    "assessment-limit",
}


def is_comparison_program(program: dict) -> bool:
    """Classify a record without computing eligibility or a household amount."""
    return (
        program["scope"] == "statewide"
        and program["category"] not in CONTEXT_CATEGORIES
    )


def _formula_starts_by_2025(name: str) -> bool:
    """Check the start date encoded in a formula method name."""
    if name == "formula":
        return True
    match = re.fullmatch(r"formula_(\d{4})(?:_(\d{2}))?(?:_(\d{2}))?", name)
    if match is None:
        return False
    year, month, day = match.groups()
    try:
        start = datetime.strptime(f"{year}-{month or '01'}-{day or '01'}", "%Y-%m-%d")
    except ValueError:
        return False
    return start.date() <= date(2025, 1, 1)


def source_variable_index(source: str, filename: str) -> dict[str, dict]:
    """Index declarations from one source file without executing its code."""
    result = {}
    try:
        tree = ast.parse(source)
    except (SyntaxError, UnicodeError, RecursionError):
        return result
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and any(
            isinstance(base, ast.Name) and base.id == "Variable" for base in node.bases
        ):
            formulas = []
            aggregation_names = {"adds", "subtracts"}
            aggregations = {}
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if item.name.startswith("formula"):
                        formulas.append(item.name)
                    elif item.name in aggregation_names:
                        aggregations[item.name] = True
                    continue
                if not isinstance(item, (ast.Assign, ast.AnnAssign)):
                    continue
                value = item.value
                if value is None:
                    continue
                targets = (
                    item.targets if isinstance(item, ast.Assign) else [item.target]
                )
                has_value = not (
                    isinstance(value, ast.Constant) and value.value is None
                )
                for target in targets:
                    if isinstance(target, ast.Name) and target.id in aggregation_names:
                        aggregations[target.id] = has_value
            result[node.name] = {
                "file": filename,
                "methods": formulas,
                "computableIn2025": any(aggregations.values())
                or any(_formula_starts_by_2025(name) for name in formulas),
            }
    return result


def variable_index(directory: Path) -> dict[str, dict]:
    """Read installed Variable classes without executing country-model code."""
    result = {}
    for path in directory.rglob("*.py"):
        try:
            source = path.read_text()
        except UnicodeDecodeError:
            continue
        result.update(source_variable_index(source, str(path.relative_to(directory))))
    return result


def canonical_variable_index(
    directory: Path, ref: str = "HEAD"
) -> tuple[str, dict[str, dict]]:
    """Index a resolved Git commit, excluding staged, dirty and untracked files."""
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
        cwd=directory,
        text=True,
        timeout=60,
    ).strip()
    prefix = "policyengine_us/variables/"
    content = subprocess.check_output(
        ["git", "archive", "--format=tar", commit, prefix.rstrip("/")],
        cwd=directory,
        timeout=60,
    )
    result = {}
    with tarfile.open(fileobj=io.BytesIO(content), mode="r:") as archive:
        for member in archive:
            if not (
                member.isfile()
                and member.name.startswith(prefix)
                and member.name.endswith(".py")
            ):
                continue
            source_file = archive.extractfile(member)
            if source_file is None:
                continue
            try:
                source = source_file.read().decode("utf-8")
            except UnicodeDecodeError:
                continue
            result.update(source_variable_index(source, member.name[len(prefix) :]))
    return commit, result


def inventory_csv(states: list[dict]) -> bytes:
    """Use the browser serializer for static CSV columns, values and escaping."""
    content = subprocess.check_output(
        [
            "bun",
            "-e",
            (
                'import { inventoryCsv } from "./lib/inventory.ts";'
                "process.stdout.write(inventoryCsv(JSON.parse(await Bun.stdin.text())));"
            ),
        ],
        input=json.dumps(states).encode(),
        cwd=ROOT,
        timeout=30,
    )
    return b"\xef\xbb\xbf" + content


def main() -> None:
    """Require national coverage and export the source inventory and audit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--canonical-model",
        type=Path,
        help="Optional Git model checkout to compare with the installed release",
    )
    parser.add_argument(
        "--canonical-ref",
        default="HEAD",
        help="Committed model ref to inspect with --canonical-model (default: HEAD)",
    )
    args = parser.parse_args()
    if args.canonical_model is None and args.canonical_ref != "HEAD":
        parser.error("--canonical-ref requires --canonical-model")
    states = [
        json.loads(p.read_text()) for p in sorted((ROOT / "data/states").glob("*.json"))
    ]
    actual = {s["code"] for s in states}
    if actual != STATE_CODES or len(states) != len(STATE_CODES):
        raise ValueError(
            f"National coverage required; missing={sorted(STATE_CODES - actual)}, extra={sorted(actual - STATE_CODES)}"
        )
    states.sort(key=lambda s: s["name"])
    released = Path(
        importlib.metadata.distribution("policyengine-us").locate_file(
            "policyengine_us/variables"
        )
    )
    index = variable_index(released)
    commit, canonical_index = (
        canonical_variable_index(args.canonical_model, args.canonical_ref)
        if args.canonical_model
        else ("not-inspected", {})
    )
    rows = []
    for state in states:
        for program in state["programs"]:
            context = not is_comparison_program(program)
            variables = program["modelVariables"]
            missing = [v for v in variables if v not in index]
            unsupported = [
                v for v in variables if v in index and not index[v]["computableIn2025"]
            ]
            present = bool(variables) and not missing and not unsupported
            rows.append(
                {
                    "id": program["id"],
                    "state": state["code"],
                    "variables": variables,
                    "missingVariables": missing,
                    "inputOnlyOrLaterFormula": unsupported,
                    "variableDetails": {v: index[v] for v in variables if v in index},
                    "status": "context"
                    if context
                    else "implementation-found"
                    if present
                    else "implementation-missing",
                    "canonicalVariables": [
                        v for v in variables if v in canonical_index
                    ],
                    "validated": False,
                }
            )
    audit = {
        "interfaceVersion": importlib.metadata.version("policyengine"),
        "modelVersion": importlib.metadata.version("policyengine-us"),
        "canonicalModelCommit": commit,
        "canonicalModelRef": args.canonical_ref
        if args.canonical_model
        else "not-inspected",
        "canonicalModelSource": "committed-git-tree"
        if args.canonical_model
        else "not-inspected",
        "programs": rows,
        "releaseReady": False,
        "limitations": [
            "A matching formula declaration available by 2025 confirms source-level implementation presence only; it does not validate legal correctness, parameters, eligibility or interactions.",
            "Research records program-specific 2025 reference periods. Assessment, tax-payment, income and filing years can differ; read each program-year field.",
            "The national relief calculator requires missing implementations, tax-year checks, source-derived household tests, interaction checks and independent review.",
            "Source research describes identified statewide programs and selected context; it does not enumerate every local program or establish exhaustive absence.",
        ],
    }
    cash = [r for r in rows if r["status"] != "context"]
    summary = {
        "jurisdictions": len(states),
        "programRecords": len(rows),
        "comparisonPrograms": len(cash),
        "implementationFound": sum(r["status"] == "implementation-found" for r in cash),
        "implementationMissing": sum(
            r["status"] == "implementation-missing" for r in cash
        ),
        "partialProfiles": sum(s["inventoryStatus"] == "partial" for s in states),
    }
    out = ROOT / "public/data"
    out.mkdir(parents=True, exist_ok=True)
    for name, content in [
        ("inventory", states),
        ("coverage", audit),
        ("summary", summary),
    ]:
        (out / f"{name}.json").write_text(json.dumps(content, indent=2) + "\n")
    (out / "inventory.csv").write_bytes(inventory_csv(states))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
