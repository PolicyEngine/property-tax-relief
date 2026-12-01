"""Pin source audits to committed content without constructing a model."""

import builtins
import importlib.util
import subprocess
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "build_inventory", ROOT / "scripts/build_inventory.py"
)
assert SPEC is not None and SPEC.loader is not None
BUILD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUILD)


def git(directory, *args):
    """Run Git only within the test's disposable repository."""
    return subprocess.check_output(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=Provenance fixture",
            "-c",
            "user.email=provenance@example.invalid",
            *args,
        ],
        cwd=directory,
        text=True,
        timeout=10,
    ).strip()


def variable_source(name, year):
    """Return declarations only; the audit must never execute their bodies."""
    return (
        f"class {name}(Variable):\n"
        f"    def formula_{year}(entity, period, parameters):\n"
        "        raise AssertionError('Source audit executed model code')\n"
    )


@pytest.fixture
def model_repo(tmp_path):
    """Commit one small source declaration, without loading PolicyEngine."""
    git(tmp_path, "init")
    variables = tmp_path / "policyengine_us/variables"
    variables.mkdir(parents=True)
    source = variables / "credit.py"
    source.write_text(variable_source("committed_credit", 2025))
    git(tmp_path, "add", "policyengine_us/variables/credit.py")
    git(tmp_path, "commit", "-m", "Fixture source")
    return tmp_path, variables, git(tmp_path, "rev-parse", "HEAD")


def test_dirty_and_staged_files_cannot_change_a_pinned_audit(model_repo):
    """Read HEAD's declarations even when every local source layer differs."""
    directory, variables, commit = model_repo
    source = variables / "credit.py"
    source.write_text(variable_source("staged_credit", 2025))
    git(directory, "add", "policyengine_us/variables/credit.py")
    source.write_text(variable_source("dirty_credit", 2025))
    (variables / "untracked.py").write_text(variable_source("untracked_credit", 2025))

    resolved, index = BUILD.canonical_variable_index(directory)

    assert resolved == commit
    assert index == {
        "committed_credit": {
            "file": "credit.py",
            "methods": ["formula_2025"],
            "computableIn2025": True,
        }
    }
    assert source.read_text() == variable_source("dirty_credit", 2025)


def test_requested_commit_can_differ_from_the_checkout_head(model_repo):
    """An upstream-style ref can exclude committed local repair work too."""
    directory, variables, canonical_commit = model_repo
    git(directory, "update-ref", "refs/remotes/upstream/main", canonical_commit)
    (variables / "credit.py").write_text(variable_source("local_repair_credit", 2025))
    git(directory, "add", "policyengine_us/variables/credit.py")
    git(directory, "commit", "-m", "Local repair fixture")

    resolved, index = BUILD.canonical_variable_index(directory, "upstream/main")

    assert git(directory, "rev-parse", "HEAD") != canonical_commit
    assert resolved == canonical_commit
    assert set(index) == {"committed_credit"}


@pytest.mark.parametrize(
    ("body", "computable"),
    [
        ("def formula_2026(entity, period):\n        raise AssertionError", False),
        ("def formula_2025(entity, period):\n        raise AssertionError", True),
        ("def formula_2024(entity, period):\n        raise AssertionError", True),
        ("def formula(entity, period):\n        raise AssertionError", True),
        ("value_type = float", False),
        ('adds = ["input"]', True),
        ('subtracts = ["input"]', True),
        ("adds = None", False),
        ("subtracts = None", False),
        ("adds: list[str] | None = None", False),
        ("subtracts: list[str] | None = None", False),
        ('adds: list[str] = ["input"]\n    adds = None', False),
        ('subtracts = ["input"]\n    subtracts: list[str] | None = None', False),
        ('adds = None\n    adds: list[str] = ["input"]', True),
        ('adds = ["input"]\n    adds: list[str]', True),
        ('adds = ["input"]\n    subtracts = ["input"]\n    adds = None', True),
        ("def adds(entity, period):\n        raise AssertionError", True),
        ("def subtracts(entity, period):\n        raise AssertionError", True),
        ("formula = lambda entity, period: 0", False),
        (
            (
                'end = "2024-12-31"\n    '
                "def formula_2024(entity, period):\n        raise AssertionError"
            ),
            True,
        ),
    ],
    ids=[
        "later-only",
        "current-year",
        "earlier-year",
        "undated",
        "input-only",
        "adds-assignment",
        "subtracts-assignment",
        "adds-none",
        "subtracts-none",
        "annotated-adds-none",
        "annotated-subtracts-none",
        "plain-reset",
        "annotated-reset",
        "assignment-after-reset",
        "annotation-after-assignment",
        "reset-preserves-other-aggregation",
        "adds-method",
        "subtracts-method",
        "formula-assignment-ignored",
        "end-ignored-by-syntactic-audit",
    ],
)
def test_declaration_boundary(body, computable):
    source = (
        "raise AssertionError('must not execute')\nclass credit(Variable):\n    "
        + body
        + "\n"
    )
    index = BUILD.source_variable_index(source, "fixture.py")
    assert set(index) == {"credit"}
    assert index["credit"]["computableIn2025"] is computable


@pytest.mark.parametrize("base", ["OtherVariable", "model.Variable"])
def test_declaration_boundary_rejects_nonmatching_bases(base):
    source = f"class credit({base}):\n    def formula(entity, period):\n        raise AssertionError\n"
    assert BUILD.source_variable_index(source, "fixture.py") == {}


@st.composite
def dated_formula(draw):
    """Generate a formula name and whether its start is by January 1, 2025."""
    precision = draw(st.integers(1, 3))
    year = draw(st.integers(2023, 2027))
    month = draw(st.integers(1, 12)) if precision >= 2 else 1
    day = draw(st.integers(1, 28)) if precision == 3 else 1
    parts = (f"{year:04d}", f"{month:02d}", f"{day:02d}")
    name = "_".join(("formula", *parts[:precision]))
    return f"def {name}(self): pass", None, (year, month, day) <= (2025, 1, 1)


@st.composite
def aggregation(draw):
    name = draw(st.sampled_from(("adds", "subtracts")))
    suffix, computable = draw(
        st.sampled_from(
            [
                (' = ["input"]', True),
                (': list[str] = ["input"]', True),
                (": list[str]", False),
                (" = []", True),
                (': str = ""', True),
                (" = None", False),
                (": list[str] | None = None", False),
            ]
        )
    )
    return name + suffix, name if "=" in suffix else None, computable


@given(
    base=st.sampled_from(
        ("Variable", "Mixin, Variable", "OtherVariable", "model.Variable", "object", "")
    ),
    body=st.lists(
        st.one_of(
            dated_formula(),
            aggregation(),
            st.sampled_from(
                [
                    ("def formula(self): pass", None, True),
                    ("def formula_2025_02_30(self): pass", None, False),
                    ("def formula_2025_helper(self): pass", None, False),
                    ("def formula_25(self): pass", None, False),
                    ("def formula_٢٠٢٥(self): pass", None, True),
                    ("def formula_፩(self): pass", None, False),
                    ("formula = lambda self: 0", None, False),
                    ("value_type = float", None, False),
                ]
            ),
        ),
        max_size=8,
    ),
)
@example(base="Variable", body=[("def formula_2025_01_02(self): pass", None, False)])
@example(base="Variable", body=[("def formula_2025_01_01(self): pass", None, True)])
@example(base="Variable", body=[("def formula_2025_02(self): pass", None, False)])
@example(base="Variable", body=[('adds: list[str] = ["input"]', "adds", True)])
@example(
    base="Variable", body=[("def formula_" + "9" * 5000 + "(self): pass", None, False)]
)
def test_source_index_declaration_rule(base, body):
    source = f"class credit({base}):\n    pass\n"
    source += "".join(f"    {line}\n" for line, _, _ in body)
    index = BUILD.source_variable_index(source, "fixture.py")

    if base in ("Variable", "Mixin, Variable"):
        assert set(index) == {"credit"}
        assert index["credit"]["file"] == "fixture.py"
        final_aggregations = {
            target: expected for _, target, expected in body if target is not None
        }
        has_formula = any(expected for _, target, expected in body if target is None)
        expected = has_formula or any(final_aggregations.values())
        assert index["credit"]["computableIn2025"] is expected
    else:
        assert index == {}


@given(st.text(alphabet=st.characters()))
@example("\ud800")
@example("0+" * 10_000 + "0")
def test_source_index_accepts_arbitrary_text(source):
    assert isinstance(BUILD.source_variable_index(source, "fixture.py"), dict)


@given(st.text())
def test_source_index_never_executes_source(payload):
    calls = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(builtins, "_source_audit_probe", calls.append, raising=False)
        source = (
            f"_source_audit_probe({payload!r})\n"
            "class Variable: pass\n"
            "class credit(Variable):\n"
            f"    adds = [_source_audit_probe({payload!r})]\n"
            f"    def formula(self): _source_audit_probe({payload!r})\n"
        )
        assert BUILD.source_variable_index(source, "fixture.py") == {
            "credit": {
                "file": "fixture.py",
                "methods": ["formula"],
                "computableIn2025": True,
            }
        }
    assert calls == []
