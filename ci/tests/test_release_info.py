import pytest
import release_info as ri
from registry import parse

REG = parse(
    {
        "schema_version": 1,
        "components": {
            "duckdb-bronze": {"path": "d", "images": ["duckdb-bronze"], "version_file": "pyproject.toml"},
            "cdc": {"path": "c", "images": ["cdc-connect", "cdc-applier"]},
            "terraform": {"path": "t"},
        },
    }
)


@pytest.mark.parametrize(
    "tag", ["v1.0.0", "duckdb-bronze/1.0.0", "duckdb-bronze/v1.0", "duckdb-bronze/v01.0.0", "x/v1.0.0+build"]
)
def test_bad_tags(tag):
    with pytest.raises(ri.ReleaseError):
        ri.parse_tag(tag)


def test_parse_tag():
    parsed = ri.parse_tag("refs/tags/cdc/v2.1.0-rc.1")
    assert (
        parsed["component"] == "cdc" and parsed["version"] == "2.1.0-rc.1" and parsed["prerelease"] == "rc.1"
    )


@pytest.mark.parametrize(
    ("version", "existing", "expected"),
    [
        ("1.4.0", [], ["1.4.0", "1.4", "1", "latest"]),
        ("1.4.1", ["cdc/v1.4.0", "cdc/v2.0.0"], ["1.4.1", "1.4", "1"]),
        ("1.3.9", ["cdc/v1.4.0"], ["1.3.9", "1.3"]),
        ("2.0.0-rc.1", ["cdc/v1.0.0"], ["2.0.0-rc.1"]),
        ("1.0.0", ["other/v9.0.0", "cdc/v3.0.0-rc.1"], ["1.0.0", "1.0", "1", "latest"]),
    ],
)
def test_floating_tags(version, existing, expected):
    assert ri.floating_tags("cdc", ri.parse_tag(f"cdc/v{version}"), existing) == expected


def test_resolve_checks_version_file(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "1.0.0"\n')
    info = ri.resolve(REG, "duckdb-bronze/v1.0.0", tmp_path, [])
    assert info["component"]["images"] == ["duckdb-bronze"] and info["prerelease"] is False
    with pytest.raises(ri.ReleaseError, match="says version"):
        ri.resolve(REG, "duckdb-bronze/v1.1.0", tmp_path, [])


def test_resolve_cargo_and_missing_file(tmp_path):
    (tmp_path / "c").mkdir()
    assert ri.resolve(REG, "cdc/v0.1.0", tmp_path, [])["tags"][0] == "0.1.0"
    (tmp_path / "r.toml").write_text('[package]\nversion = "0.2.0"\n')
    assert ri.declared_version(tmp_path / "r.toml") == "0.2.0"


@pytest.mark.parametrize(
    ("tag", "message"), [("nope/v1.0.0", "unknown component"), ("terraform/v1.0.0", "no images")]
)
def test_resolve_errors(tmp_path, tag, message):
    with pytest.raises(ri.ReleaseError, match=message):
        ri.resolve(REG, tag, tmp_path, [])
