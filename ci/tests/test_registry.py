import re

import pytest
from conftest import ROOT
from registry import RegistryError, glob_to_regex, load, matches, parse


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("a/**", "a/b", True),
        ("a/**", "a/b/c.py", True),
        ("a/**", "ab/c", False),
        ("**/*.md", "README.md", True),
        ("**/*.md", "x/y/README.md", True),
        ("**/*.md", "x/y/README.mdx", False),
        ("*.py", "main.py", True),
        ("*.py", "src/main.py", False),
        ("a/?.txt", "a/b.txt", True),
        ("a/?.txt", "a/bc.txt", False),
        ("docs/component-contract.md", "docs/component-contract.md", True),
        ("a.b", "aXb", False),
    ],
)
def test_glob(pattern, path, expected):
    assert bool(glob_to_regex(pattern).fullmatch(path)) is expected


def test_last_match_wins():
    patterns = ["a/**", "!**/*.md", "a/SPEC.md"]
    assert matches("a/x.py", patterns)
    assert not matches("a/README.md", patterns)
    assert matches("a/SPEC.md", patterns)
    assert not matches("b/x.py", patterns)


def base(**components):
    return {"schema_version": 1, "components": components}


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"schema_version": 2}, "schema_version"),
        ({"schema_version": 1, "bogus": 1}, "unknown top-level"),
        (base(a1={"path": "a", "toolchains": ["cobol"]}), "unknown"),
        (base(a1={"path": "a", "services": ["redis"]}), "unknown"),
        (base(a1={"path": "a", "typo": 1}), "unknown keys"),
        (base(a1={"path": "/abs"}), "relative"),
        (base(a1={"path": "a"}, b1={"path": "a"}), "already used"),
        (base(a1={"path": "a", "depends_on": ["zz"]}), "unknown component"),
        (base(a1={"path": "a", "depends_on": ["b1"]}, b1={"path": "b", "depends_on": ["a1"]}), "cycle"),
        (base(a1={"path": "a", "images": ["x"]}, b1={"path": "b", "images": ["x"]}), "declared by"),
        (base(a1={"path": "a", "images": ["Bad_Name!"]}), "invalid image"),
        (base(a1={"path": "a", "integration_timeout_minutes": 0}), "1..360"),
        (base(Bad={"path": "a"}), "invalid name"),
        (base(a1={"path": "a", "rust_workspace": "b"}), "needs the rust toolchain"),
        (base(a1={"path": "a", "toolchains": ["rust"], "rust_workspace": "../b"}), "relative"),
    ],
)
def test_invalid_registry(data, message):
    with pytest.raises(RegistryError, match=re.escape(message)):
        parse(data)


def test_repository_registry_is_valid():
    registry = load()
    assert "ci" in registry.components
    assert registry.run_all


def test_rust_workspace_reaches_the_matrix():
    registry = parse(
        base(
            a1={"path": "a", "toolchains": ["rust"]},
            b1={"path": "b", "toolchains": ["rust"], "rust_workspace": "a"},
        )
    )
    assert [c.matrix_entry()["rust_workspace"] for c in registry.enabled()] == ["a", "a"]


def test_rust_workspaces_have_a_lockfile():
    """setup-rust caches nothing for a folder without Cargo.lock."""
    for comp in load().enabled():
        if comp.rust_workspace:
            assert (ROOT / comp.rust_workspace / "Cargo.lock").is_file(), comp.name


def test_registered_components_follow_the_contract():
    """Every present component folder has a Makefile with the five contract targets."""
    gaps = []
    for comp in load().enabled():
        folder = ROOT / comp.path
        if not folder.is_dir():
            continue
        makefile = folder / "Makefile"
        if not makefile.is_file():
            gaps.append(f"{comp.path}: no Makefile")
            continue
        text = makefile.read_text()
        for target in ("lint", "test-unit", "test-integration", "image", "clean"):
            if not re.search(rf"^{re.escape(target)}\s*:", text, re.M) and not re.search(
                rf"^[^#\n]*\b{re.escape(target)}\b[^\n]*:", text, re.M
            ):
                gaps.append(f"{comp.path}: no '{target}' target")
    assert not gaps, gaps


def test_components_with_images_can_test_them():
    """The `image` job of CI calls `make test-image` for every component that declares images."""
    target = re.compile(r"^test-image\s*:", re.M)
    with_images = [comp.path for comp in load().enabled() if comp.images]
    missing = [path for path in with_images if not target.search((ROOT / path / "Makefile").read_text())]
    assert not missing, f"no 'test-image' target: {missing}"


def test_no_published_image_goes_untested():
    """CD and releases push what `test-image` ran: for a component with images it cannot be an empty target."""
    recipe = re.compile(r"^test-image\s*:.*\n((?:\t.*\n)*)", re.M)
    idle = []
    for comp in load().enabled():
        found = recipe.search((ROOT / comp.path / "Makefile").read_text())
        if comp.images and found and "nothing to do" in found.group(1):
            idle.append(comp.path)
    assert not idle, f"'test-image' tests nothing: {idle}"


def test_unregistered_makefiles_are_reported():
    """A folder that follows the contract but is not in the registry would never run in CI."""
    registered = {c.path for c in load().components.values()}
    found = set()
    for makefile in ROOT.glob("**/Makefile"):
        rel = makefile.parent.relative_to(ROOT).as_posix()
        if rel == ".":  # the root Makefile only delegates to the registered components
            continue
        if any(part.startswith(".") or part in {"node_modules", "target"} for part in rel.split("/")):
            continue
        if re.search(r"^test-unit\s*:", makefile.read_text(), re.M):
            found.add(rel)
    assert found <= registered, f"not in ci/components.toml: {sorted(found - registered)}"
