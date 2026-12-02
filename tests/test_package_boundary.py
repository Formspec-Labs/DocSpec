"""The installed package boundary keeps repository code and production imports inside DocSpec.

The wheel ships its schemas and entry points, core import plus CLI help need no optional dependency, and
named exceptions (the shared canonical JSON gateway, reader modules, type-only pyarrow/duckdb/msgspec
imports) are asserted as exactly observed rather than merely allowed.
"""
from __future__ import annotations

import ast
import configparser
import json
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from importlib.metadata import version
from pathlib import Path

from docspec import __version__
from docspec.domain.identity import canonical_json_file_bytes, sha256_digest
from docspec.domain.source_catalog import source_catalog_schemas

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_ROOT = ROOT / "src" / "docspec"
SOURCE_CATALOG_SCHEMA_ROOT = PRODUCTION_ROOT / "schemas" / "source_catalog" / "1.0"
REPOSITORY_CODE_ROOTS = ("src", "tests", "tools")

# Match literal sibling checkout paths while allowing distribution names and
# remote repository URLs. Actual package imports are checked separately.
SIBLING_CHECKOUT_PATH = re.compile(r"(?:^|/)spicy[-_]regs(?:/|\Z)")
SIBLING_PACKAGE_ROOTS = frozenset({"spicy_regs", "spicyregs"})
# This one core module delegates canonical JSON to the shared public package.
SHARED_CANONICAL_GATEWAY = "src/docspec/domain/identity.py"
# An absolute path whose first segment is a home-directory root belongs to one
# developer's machine, so it can only reach code this repository does not own.
HOME_DIRECTORY_ROOTS = frozenset({"Users", "home"})

ADAPTER_ONLY_SIBLING_PACKAGES = frozenset(
    {
        "refspec",
        "rulespec",
        "spicy_docs",
        "spicy_regs",
        "spicyregs",
        "spicysearch",
    }
)


def _production_files() -> list[Path]:
    return sorted(PRODUCTION_ROOT.rglob("*.py"))


def _absolute_imports(path: Path) -> set[str]:
    """Return the absolute import names in ``path``, including level-0 ``ImportFrom`` modules."""
    imports: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imports.add(node.module)
    return imports


def _repository_code_files() -> list[Path]:
    return sorted(path for name in REPOSITORY_CODE_ROOTS for path in (ROOT / name).rglob("*.py"))


def test_repository_code_avoids_sibling_imports_and_personal_checkout_paths() -> None:
    """Repository code consumes pinned inputs rather than sibling worktrees."""

    files = _repository_code_files()
    assert files, "the repository must contain code under src/, tests/, and tools/"

    violations: list[str] = []
    for path in files:
        relative = path.relative_to(ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                value = node.value
                segments = value.split("/")
                if len(segments) > 1 and not segments[0] and segments[1] in HOME_DIRECTORY_ROOTS:
                    violations.append(f"{relative}:{node.lineno} names a home directory: {value!r}")
                if "/" in value and SIBLING_CHECKOUT_PATH.search(value):
                    violations.append(f"{relative}:{node.lineno} names a SpicyRegs path: {value!r}")

    for imported in (name for path in files for name in _absolute_imports(path)):
        if imported.partition(".")[0] in SIBLING_PACKAGE_ROOTS:
            violations.append(f"a repository module imports {imported}")

    assert violations == []


def test_project_declares_shared_artifact_utilities_and_one_command() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    provider = json.loads((ROOT / "vendor/spicy_docs.json").read_text(encoding="utf-8"))

    assert project["project"]["version"] == __version__
    assert "rulespec-artifacts==1.1.3" in project["project"]["dependencies"]
    assert "pytz>=2026,<2027" in project["project"]["dependencies"]
    assert project["tool"]["uv"]["sources"]["rulespec-artifacts"] == {
        "path": "vendor/rulespec_artifacts-1.1.3-py3-none-any.whl"
    }
    assert project["tool"]["uv"]["sources"]["spicy-docs"] == {
        "path": "vendor/" + provider["filename"]
    }
    assert project["tool"]["uv"]["sources"]["spicy-docs-citations"] == {
        "path": "vendor/spicy_docs_citations-1.2.0-py3-none-any.whl"
    }
    assert set(project["tool"]["uv"]["sources"]) == {"rulespec-artifacts", "spicy-docs", "spicy-docs-citations"}
    assert project["project"]["scripts"] == {"docspec": "docspec.entrypoint:main"}
    assert set(project["project"]["optional-dependencies"]) == {
        "dagster",
        "http",
        "ocr",
        "ocr-vlm",
        "pdf",
        "s3",
        "tokens",
    }

    extras = project["project"]["optional-dependencies"]
    assert "spicy-docs==" + provider["version"] in project["project"]["dependencies"]
    assert any(requirement.startswith("httpx") for requirement in extras["http"])
    assert extras["pdf"] == [f"spicy-docs[pdf-pypdf]=={provider["version"]}"]
    assert extras["ocr"] == [f"spicy-docs[pdf,pdf-apple]=={provider["version"]}"]
    assert extras["ocr-vlm"] == [f"spicy-docs[pdf,pdf-docling,pdf-mlx]=={provider["version"]}"]
    assert any(requirement.startswith("boto3") for requirement in extras["s3"])
    assert any(requirement.startswith("dagster") for requirement in extras["dagster"])
    assert any(requirement.startswith("tiktoken") for requirement in extras["tokens"])
    assert project["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]


def test_checked_in_source_catalog_schemas_equal_domain_generation() -> None:
    generated = source_catalog_schemas()

    assert {path.name for path in SOURCE_CATALOG_SCHEMA_ROOT.iterdir()} == set(generated)
    for name, schema in generated.items():
        assert (SOURCE_CATALOG_SCHEMA_ROOT / name).read_bytes() == canonical_json_file_bytes(schema)


def test_production_imports_stay_inside_the_standalone_boundary() -> None:
    files = _production_files()
    assert files, "the installed DocSpec package must contain production modules"

    violations: list[str] = []
    shared_imports = {
        (SHARED_CANONICAL_GATEWAY, "rulespec_artifacts"),
        # Source readers own syntax; DocSpec retains layout and evidence policy.
        ("src/docspec/processing/extraction.py", "spicy_docs.reading.markup"),
        ("src/docspec/processing/extraction.py", "spicy_docs.reading.image_header"),
        ("src/docspec/processing/extraction.py", "spicy_docs.reading.json_input"),
        ("src/docspec/processing/segmentation.py", "spicy_docs.reading.json_input"),
        ("src/docspec/processing/visible_text.py", "spicy_docs.reading.markup"),
        # The optional PDF profile delegates only raw page reading.
        ("src/docspec/processing/extraction.py", "spicy_docs.extraction.pypdf"),
        # Native interchange annotations are type-only; importing ports stays light.
        ("src/docspec/ports/record_storage.py", "duckdb"),
        ("src/docspec/ports/record_storage.py", "pyarrow"),
        ("src/docspec/ports/record_storage.py", "pyarrow.compute"),
        ("src/docspec/application/core_maintenance.py", "pyarrow"),
        ("src/docspec/application/core_dependencies.py", "msgspec"),
        ("src/docspec/domain/core.py", "msgspec"),
        ("src/docspec/domain/core_admission.py", "msgspec"),
    }
    observed_shared_imports: set[tuple[str, str]] = set()
    for path in files:
        relative_parts = path.relative_to(PRODUCTION_ROOT).parts
        is_adapter = relative_parts[0] == "adapters"
        is_composition_surface = relative_parts[0] in {"cli", "cli_io.py", "entrypoint.py", "runtime"}
        for imported in _absolute_imports(path):
            root_name = imported.partition(".")[0]
            edge = (path.relative_to(ROOT).as_posix(), imported)
            if edge in shared_imports:
                observed_shared_imports.add(edge)
            if (
                not is_adapter
                and not is_composition_surface
                and root_name in ADAPTER_ONLY_SIBLING_PACKAGES
                and edge not in shared_imports
            ):
                violations.append(f"{path.relative_to(ROOT)} imports {imported}")
            if (
                not is_adapter
                and not is_composition_surface
                and root_name != "docspec"
                and root_name not in sys.stdlib_module_names
                and edge not in shared_imports
            ):
                violations.append(f"{path.relative_to(ROOT)} imports undeclared core dependency {imported}")

    assert violations == []
    assert observed_shared_imports == shared_imports


def test_core_import_and_cli_help_need_no_optional_dependency() -> None:
    import_result = subprocess.run(
        [sys.executable, "-I", "-c", "import docspec"],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
    )
    assert import_result.returncode == 0, import_result.stderr

    help_result = subprocess.run(
        [sys.executable, "-I", "-m", "docspec.entrypoint", "--help"],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
    )
    assert help_result.returncode == 0, help_result.stderr
    assert "DocSpec" in help_result.stdout or "docspec" in help_result.stdout


def test_dagster_adapter_import_is_lazy() -> None:
    import docspec.adapters as adapters

    assert callable(adapters.build_dagster_definitions)
    isolated = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import sys; from docspec.adapters import build_dagster_definitions; assert 'dagster' not in sys.modules",
        ],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
    )
    assert isolated.returncode == 0, isolated.stderr


def test_installed_wheel_preserves_public_runtime_and_packaged_resources(tmp_path: Path, docspec_wheel: Path) -> None:
    uv = shutil.which("uv")
    assert uv is not None, "the package release test requires uv"

    wheel = docspec_wheel

    with zipfile.ZipFile(wheel) as archive:
        members = set(archive.namelist())
        assert members
        assert all(name.startswith(("docspec/", "docspec-")) for name in members)
        assert not any(Path(name).suffix in {".pyc", ".pyo"} for name in members)

        assert not any(name.startswith("docspec/storage_profiles/") for name in members)

        for name, schema in source_catalog_schemas().items():
            member = f"docspec/schemas/source_catalog/1.0/{name}"
            assert member in members
            assert archive.read(member) == canonical_json_file_bytes(schema)

        entry_points_name = next(name for name in members if name.endswith(".dist-info/entry_points.txt"))
        parser = configparser.ConfigParser()
        parser.read_string(archive.read(entry_points_name).decode("utf-8"))
        assert dict(parser["console_scripts"]) == {"docspec": "docspec.entrypoint:main"}

    environment = tmp_path / "wheel-environment"
    create_environment = subprocess.run(
        [uv, "venv", "--python", sys.executable, str(environment)],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
    )
    assert create_environment.returncode == 0, create_environment.stderr
    environment_python = environment / "bin" / "python"
    # Until package publication is separately authorized, these exact wheels
    # are the metadata consumer installation bundle. No sibling checkout,
    # legacy document extra, or editable path participates in this test.
    install = subprocess.run(
        [
            uv,
            "pip",
            "install",
            "--python",
            str(environment_python),
            str(ROOT / "vendor" / "rulespec_artifacts-1.1.3-py3-none-any.whl"),
            str(ROOT / "vendor" / "spicy_docs_citations-1.2.0-py3-none-any.whl"),
            str(ROOT / "vendor" / json.loads((ROOT / "vendor/spicy_docs.json").read_text())["filename"]),
            str(wheel),
        ],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
    )
    assert install.returncode == 0, install.stderr
    import_result = subprocess.run(
        [
            environment_python,
            "-I",
            "-c",
            (
                "import docspec; "
                "import docspec.entrypoint; "
                "from pathlib import Path; "
                "from docspec.runtime import CoreWorkspace; "
                "workspace = CoreWorkspace(Path.cwd() / 'core-import-probe'); "
                "workspace.create('state', [('key', {'value': 1})]); "
                "assert next(workspace.rows('state'))[0] == 'key'; workspace.close(); "
                "import duckdb; "
                "from datetime import datetime, UTC; "
                "connection = duckdb.connect(); "
                "stamp = connection.sql(\"SELECT TIMESTAMPTZ '2026-01-01 00:00:00+00'\").fetchone()[0]; "
                "assert stamp == datetime(2026, 1, 1, tzinfo=UTC); connection.close(); "
                "from docspec.adapters import build_dagster_definitions; "
                "assert callable(build_dagster_definitions); "
                "from docspec.adapters import create_docling_ocr_extractor, DOCLING_OCR_MODELS; "
                "assert callable(create_docling_ocr_extractor); "
                "assert set(DOCLING_OCR_MODELS) == {'ovisocr2', 'glm-ocr', 'nuextract3'}; "
                "from docspec.source_catalog import requested_universe_set_digest; "
                "from docspec.source_catalog import AdmittedSourceCatalog, open_admitted_source_catalog; "
                "assert requested_universe_set_digest(0, ()).startswith('sha256:'); "
                "import importlib.util, sys; "
                "assert 'docling' not in sys.modules and 'mlx_vlm' not in sys.modules; "
                    "import docspec.cli; "
                    "import docspec.result_export; "
                "assert importlib.util.find_spec('rulespec_conformance') is None; "
                "assert importlib.util.find_spec('refspec') is None; "
                "assert importlib.util.find_spec('rdflib') is None; "
                "assert importlib.util.find_spec('dagster') is None"
            ),
        ],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        text=True,
    )
    assert import_result.returncode == 0, import_result.stderr
    help_result = subprocess.run(
        [environment / "bin" / "docspec", "--help"],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        text=True,
    )
    assert help_result.returncode == 0, help_result.stderr
    assert "DocSpec" in help_result.stdout or "docspec" in help_result.stdout
    source_catalog_help = subprocess.run(
        [environment / "bin" / "docspec", "source-catalog", "--help"],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        text=True,
    )
    assert source_catalog_help.returncode == 0, source_catalog_help.stderr
    assert "source-catalog" in source_catalog_help.stdout

    state_help = subprocess.run(
        [environment / "bin" / "docspec", "state", "--help"],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        text=True,
    )
    assert state_help.returncode == 0, state_help.stderr
    assert "create" in state_help.stdout and "revise" in state_help.stdout

    # Reuse the documented source fixture, but execute the typed API from the
    # installed wheel, outside the checkout and without a caller JSON request.
    examples = tmp_path / "examples"
    examples.mkdir()
    for filename in ("offline_demo.py", "phrase_match_processor.py", "dataset_example_support.py", "core_values.py"):
        shutil.copy2(ROOT / "examples" / filename, examples / filename)
    shutil.copytree(ROOT / "examples/offline", examples / "offline")
    shutil.copy2(ROOT / "tests/support/installed_runtime_probe.py", tmp_path / "runtime_probe.py")
    runtime_result = subprocess.run(
        [environment_python, "-I", str(tmp_path / "runtime_probe.py"), sha256_digest(wheel.read_bytes())],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        text=True,
    )
    assert runtime_result.returncode == 0, runtime_result.stderr
    assert "retained capture, processed without refetching, reused exact results and verified independent evidence" in runtime_result.stdout
    # Reuse the same behavioral test against the installed wheel: phase-by-phase
    # call observations belong in one test, not in the contributor example.
    install_test_runner = subprocess.run(
        [uv, "pip", "install", "--python", str(environment_python), f"pytest=={version('pytest')}"],
        cwd=tmp_path, capture_output=True, check=False, text=True,
    )
    assert install_test_runner.returncode == 0, install_test_runner.stderr
    (tmp_path / "tests/support").mkdir(parents=True)
    for filename in ("__init__.py", "support/__init__.py", "support/network.py"):
        shutil.copy2(ROOT / "tests" / filename, tmp_path / "tests" / filename)
    shutil.copy2(ROOT / "tests/test_offline_example.py", tmp_path / "test_offline_example.py")
    shutil.copy2(ROOT / "tests/test_core_values_example.py", tmp_path / "test_core_values_example.py")
    example_result = subprocess.run(
        [environment_python, "-I", "-c",
         "import pathlib, pytest, sys; "
         f"sys.path.insert(0, {str(tmp_path)!r}); "
         "import docspec; assert pathlib.Path(docspec.__file__).is_relative_to(sys.prefix); "
         "sys.exit(pytest.main(['-q', 'test_offline_example.py', 'test_core_values_example.py']))"],
        cwd=tmp_path, capture_output=True, check=False, text=True,
    )
    assert example_result.returncode == 0, example_result.stdout + example_result.stderr
