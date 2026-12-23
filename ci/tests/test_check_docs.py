"""ci/scripts/check_docs.py on a small fake repository, and on this one."""

import subprocess

import pytest
from check_docs import DocsChecker, anchors, slug
from conftest import ROOT

HEADER = (ROOT / "ci" / "components.toml").read_text().split("\n[components.")[0]
APP_COMPONENT = """
[components.app]
path = "app"
description = "x"
toolchains = []
services = []
images = []
"""
SUB_COMPONENT = """
[components.sub]
path = "app/sub"
description = "x"
toolchains = []
services = []
images = []
"""
GOOD_README = "# Root\n\n[readme](app/README.md#how-it-runs) [agents](app/AGENTS.md)\n\n`make -C app lint`\n"
GOOD_LLMS = "# App\n\n- [app](app/README.md): the app\n"
APP_MISSING = "llms.txt: component app is not named: add a link to app/README.md"
SUB_MISSING = (
    "llms.txt: component sub is not named: add a link to app/sub/README.md, or a folder above it such as app/"
)


@pytest.fixture
def repo(tmp_path):
    def build(**changed):
        files = {
            "README.md": GOOD_README,
            "app/README.md": "# App\n\n## How it runs\n",
            "app/AGENTS.md": "# Agents\n",
            "app/Makefile": "lint test-unit:\n\ttrue\n",
            "ci/components.toml": HEADER + APP_COMPONENT,
            "llms.txt": GOOD_LLMS,
        }
        files.update({name.replace("__", "/"): text for name, text in changed.items()})
        for name, text in files.items():
            if text is None:
                continue
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text)
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        return list(DocsChecker(tmp_path).problems())

    return build


def test_a_consistent_repository_has_no_problems(repo):
    assert repo() == []


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        ({"app/README.md": "# App\n## How it runs\n[x](gone.md)\n"}, "app/README.md: broken link gone.md"),
        ({"app/README.md": "# App\n"}, "README.md: no heading for app/README.md#how-it-runs"),
        (
            {"README.md": GOOD_README + "`make -C app deploy`\n"},
            "README.md: `make -C app deploy` does not exist",
        ),
        ({"app/AGENTS.md": None, "README.md": "[a](app/README.md)\n"}, "app/AGENTS.md: missing"),
        ({"llms.txt": None}, "llms.txt: missing"),
    ],
)
def test_reports_each_problem(repo, changed, expected):
    assert repo(**changed) == [expected]


@pytest.mark.parametrize(
    ("llms", "named"),
    [
        ("- [app](app/README.md)\n", True),
        ("- [app](app/AGENTS.md)\n", True),
        ("- [app](app/)\n", True),
        ("- [the app](README.md) and app/\n", True),
        ("- [app](app)\n", False),  # a bare word is not a path
        ("- the app and the ci tools\n", False),
        ("- [x](myapp/README.md) and [y](xapp/)\n", False),  # the name inside another path
        ("# Nothing here\n", False),
    ],
)
def test_llms_txt_names_each_component_by_its_path(repo, llms, named):
    assert repo(**{"llms.txt": llms}) == ([] if named else [APP_MISSING])


def test_a_folder_named_by_llms_txt_counts_the_components_below_it(repo):
    files = {
        "ci/components.toml": HEADER + APP_COMPONENT + SUB_COMPONENT,
        "app/sub/README.md": "# Sub\n",
        "app/sub/AGENTS.md": "# Sub\n",
        "README.md": GOOD_README + "[sub](app/sub/README.md) [sub agents](app/sub/AGENTS.md)\n",
    }
    assert repo(**files, **{"llms.txt": "- [app](app/)\n"}) == []
    assert repo(**files, **{"llms.txt": "- [app](app/README.md)\n"}) == [SUB_MISSING]


def test_a_component_page_the_root_does_not_link_is_reported(repo):
    problems = repo(**{"README.md": "[a](app/README.md)\n"})
    assert "README.md: does not link app/AGENTS.md" in problems


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        ({"app/notes.md": "# Notes\n"}, ["app/notes.md: not reachable from README.md or AGENTS.md"]),
        ({"app/README.md": "# App\n## How it runs\n[n](notes.md)\n", "app/notes.md": "# Notes\n"}, []),
        ({"AGENTS.md": "[n](app/notes.md)\n", "app/notes.md": "# Notes\n"}, []),
        ({"app/notes.md": "# Notes\n", "AGENTS.md": "[n](app/notes.md)\n"}, []),
        ({".github/pull_request_template.md": "# PR\n"}, []),
    ],
)
def test_a_page_must_be_reachable_from_the_root_docs(repo, changed, expected):
    assert repo(**changed) == expected


def test_a_documented_folder_needs_both_pages(repo):
    readme = GOOD_README + "[scripts](scripts/AGENTS.md)\n"
    problems = repo(**{"scripts__run.sh": "", "scripts__AGENTS.md": "", "README.md": readme})
    assert problems == ["scripts/README.md: missing"]


GONE = "app/AGENTS.md: the file map names {}, which does not exist"


@pytest.mark.parametrize(
    ("file_map", "gone"),
    [
        ("app/\n├── README.md   # people\n└── src/        # code\n    └── main.py\n", []),
        ("app/\n├── old.py  # renamed\n└── src/\n    └── main.py\n", ["old.py"]),
        ("app/\n├── old/\n│   └── main.py\n└── Makefile\n", ["old/", "old/main.py"]),
        ("app/\n└── src/\n    ├── README.md\n    └── main.py, gone.py\n", ["src/README.md", "src/gone.py"]),
        ("src/\n└── main.py  see old.py\n", []),
        ("src/\n└── gone.py\n", ["gone.py"]),
        ("├── src/main.py, util.py\n└── src/*.py, <name>.py, words\n", []),
        ("├── src/{main,util}.py\n└── src/{main,gone}.py\n", ["src/gone.py"]),
        ("app/\n└── <name>/\n    └── main.py\n", []),
        ("total 3\n└─ gone.py\n", []),
    ],
)
def test_a_file_map_names_only_files_that_exist(repo, file_map, gone):
    page = f"# Agents\n\n```\n{file_map}```\n"
    problems = repo(**{"app/AGENTS.md": page, "app/src/main.py": "", "app/src/util.py": ""})
    assert problems == [GONE.format(name) for name in gone]


@pytest.mark.parametrize(
    ("diagram", "count"),
    [
        ("flowchart LR\n  A[NAT gateway(s)]\n", 1),
        ('flowchart LR\n  A["NAT gateway(s)"] --> B[(db)]\n', 0),
        ("flowchart LR\n  A[lake <env>] --> B[a<br/>b]\n", 1),
        ("sequenceDiagram\n  A->>B: parse; write\n", 1),
        ("sequenceDiagram\n  A->>B: read <topic>\n", 1),
        ("sequenceDiagram\n  A->>B: parse, write TOPIC\n", 0),
    ],
)
def test_mermaid_that_github_does_not_render(repo, diagram, count):
    assert len(repo(**{"app/AGENTS.md": f"# Agents\n\n```mermaid\n{diagram}```\n"})) == count


def test_anchors_follow_github():
    assert slug("CI/CD: `make` and [docs](x.md)") == "cicd-make-and-docs"
    assert anchors("# A b\n# A b\n```\n# not a heading\n```\n") == {"a-b", "a-b-1"}


def test_the_docs_of_this_repository():
    assert list(DocsChecker(ROOT).problems()) == []
