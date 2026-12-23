import subprocess
import sys

import pytest
from conftest import ROOT, SCRIPTS
from registry import DEFAULT_REGISTRY, load
from resolve_components import resolve

HELPER = SCRIPTS / "resolve_components.py"


def helper(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(HELPER), *args], capture_output=True, text=True, check=False)


def make(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["make", *args], cwd=ROOT, capture_output=True, text=True, check=False)


def test_an_unknown_name_fails_and_suggests_the_nearest():
    done = helper("airfow")
    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr == "airfow is not a component. Did you mean airflow?\n"


def test_a_registered_name_resolves():
    done = helper("duckdb-bronze")
    assert done.returncode == 0
    assert done.stdout == "duckdb-bronze=processors/duckdb/bronze\n"


def test_a_registered_folder_resolves_to_its_name():
    done = helper("processors/duckdb/bronze/")
    assert done.returncode == 0
    assert done.stdout == "duckdb-bronze=processors/duckdb/bronze\n"


def test_several_names_with_one_wrong_report_only_that_one():
    done = helper("ci", "analytics", "airfow")
    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr.splitlines() == ["airfow is not a component. Did you mean airflow?"]


def test_a_name_with_nothing_near_it_points_to_the_list():
    done = helper("zzzqqq")
    assert done.returncode == 1
    assert done.stderr == "zzzqqq is not a component. See the names with: make components\n"


def test_an_empty_list_is_an_error_not_a_pass():
    done = helper()
    assert done.returncode == 1
    assert "COMPONENTS is empty" in done.stderr


def test_a_misspelled_folder_suggests_the_folder():
    done = helper("processors/duckdb/brnze")
    assert done.returncode == 1
    expected = "processors/duckdb/brnze is not a component. Did you mean processors/duckdb/bronze?\n"
    assert done.stderr == expected


def test_every_registered_name_and_folder_still_resolves():
    registry = load(DEFAULT_REGISTRY)
    for comp in registry.enabled():
        found, errors = resolve(registry, [comp.name, comp.path])
        assert errors == []
        assert found == [f"{comp.name}={comp.path}"]


def test_make_lists_the_enabled_components_from_the_registry():
    done = helper("--registry")
    assert done.returncode == 0
    expected = [f"{c.name}={c.path}" for c in load(DEFAULT_REGISTRY).enabled()]
    assert done.stdout.splitlines() == expected


@pytest.mark.parametrize("target", ["lint", "test-unit", "image", "clean"])
def test_make_stops_before_any_target_runs_on_an_unknown_name(target):
    done = make(target, "COMPONENTS=airfow")
    assert done.returncode != 0
    assert "airfow is not a component. Did you mean airflow?" in done.stderr
    assert "== " not in done.stdout


def test_make_stops_on_an_empty_list():
    done = make("lint", "COMPONENTS=")
    assert done.returncode != 0
    assert "COMPONENTS is empty" in done.stderr
    assert "== " not in done.stdout


@pytest.mark.parametrize("names", ["ci", "processors/duckdb/bronze", "ci analytics"])
def test_make_accepts_names_and_folders(names):
    done = make("check-components", f"COMPONENTS={names}")
    assert done.returncode == 0, done.stderr
