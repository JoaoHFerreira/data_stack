#!/usr/bin/env python3
"""Check that the Markdown docs still match the repository.

Usage:
    check_docs.py [--root .]

Checks: relative links and their #anchors, `make -C <folder> <target>` commands, a README.md
and AGENTS.md for every registered component and every folder of DOC_FOLDERS, both linked from
the root README, every Markdown file reachable by links from the root README.md or AGENTS.md,
the files that a file map names (a drawing with `├── name`), every component named in llms.txt
by its folder (or a folder above it), and a few Mermaid mistakes that GitHub refuses to render.
Prints one line per problem.

Exit codes: 0 ok, 1 problems found.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from registry import Component, load

FENCED = re.compile(r"^```.*?^```", re.M | re.S)
MERMAID = re.compile(r"^```mermaid\n(.*?)^```", re.M | re.S)
LINK = re.compile(r"\]\(([^)\s]+)\)")
MAKE = re.compile(r"make -C ([\w./-]+) ([a-z][\w-]*)")
UNQUOTED_LABEL_WITH_PARENS = re.compile(r"\w\[(?![\"(\[/])[^\]\"]*\([^\]\"]*\]")
LOST_PLACEHOLDER = re.compile(r"<(?!br\b|-)[a-z][\w-]*>")
MAP_ENTRY = re.compile(r"((?:[│ ] {3})*)[├└]── (.+)")
MAP_COMMENT = re.compile(r"\s+#|\s{2,}")
MAP_BRACES = re.compile(r"(\S*)\{(\S+?)\}(\S*)")
# What a map names for certain: a file with an extension, or a folder with its slash. A pattern such
# as `*.py` or `<name>/` is left alone, and so is a word.
MAP_NAME = re.compile(r"(?=.*\.|.*/$)[\w.-][\w./-]*")
DOCS = ("README.md", "AGENTS.md")
# Folders that are not components but need both pages too (checked when the folder exists).
DOC_FOLDERS = ("analytics", "metabase", "processors", "scripts", "terraform/envs", "tests")
ROOT_DOCS = DOCS
# Markdown that is read by a tool, not followed by links: GitHub loads it by its name.
UNREACHABLE_OK = frozenset({".github/pull_request_template.md"})
LLMS = "llms.txt"
# A path as it is written in text (`e2e/cdc/README.md`, `processors/`). A word such as `ci` is not one.
PATH = re.compile(r"(?<![\w./-])[\w.-]+(?:/[\w.-]+)*/?")


def named_folders(text: str) -> tuple[set[str], set[str]]:
    """The folders that a page names: `x/` names x and what is below it, `x/README.md` names x only."""
    below: set[str] = set()
    own: set[str] = set()
    for path in PATH.findall(text):
        if path.endswith("/"):
            below.add(path.rstrip("/"))
        elif path.endswith(".md") and "/" in path:
            own.add(path.rpartition("/")[0])
    return below, own


def slug(heading: str) -> str:
    """The anchor GitHub gives to a heading."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).replace("`", "").strip().lower()
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def anchors(markdown: str) -> set[str]:
    seen: Counter[str] = Counter()
    found = set()
    for heading in re.findall(r"^#{1,6} (.+)$", FENCED.sub("", markdown), re.M):
        name = slug(heading)
        found.add(f"{name}-{seen[name]}" if seen[name] else name)
        seen[name] += 1
    return found


def sequence_mistake(line: str) -> str | None:
    if ";" in line:
        return "sequence text cannot contain ';' (nor &lt;name&gt;, write NAME)"
    if LOST_PLACEHOLDER.search(line):
        return "drops <name> in sequence text, write NAME"
    return None


def flowchart_mistake(line: str) -> str | None:
    if LOST_PLACEHOLDER.search(line):
        return "drops <name> in labels, write &lt;name&gt;"
    if UNQUOTED_LABEL_WITH_PARENS.search(line):
        return 'needs quotes around a label with parentheses, ["..."]'
    return None


def map_names(column: str) -> list[str]:
    """`src/a.py, b.py` and `src/{a,b}.py` name src/a.py and src/b.py."""
    column = MAP_BRACES.sub(lambda m: " ".join(m[1] + part + m[3] for part in m[2].split(",")), column)
    names = [name for name in re.split(r"[,\s]+", column) if MAP_NAME.fullmatch(name)]
    folder = names[0].rstrip("/").rpartition("/")[0] if names else ""
    return [f"{folder}/{name}" if folder and "/" not in name else name for name in names]


def file_map(drawing: str) -> tuple[str, list[str]]:
    """The folder on the first line of a file map, and the paths below it that the map names."""
    root = ""
    above: list[str] = []
    paths = []
    for line in drawing.splitlines():
        entry = MAP_ENTRY.match(line)
        column = MAP_COMMENT.split(entry[2] if entry else line)[0]
        if entry is None:
            root = root or next((name for name in map_names(column) if name == column), "")
            continue
        above = above[: len(entry[1]) // 4]
        if all(MAP_NAME.fullmatch(folder) for folder in above):
            paths += ["".join([*above, name]) for name in map_names(column)]
        above.append(column.rstrip("/") + "/")
    return root, paths


class DocsChecker:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        listed = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=True,
        )
        self.files = {name for name in listed.stdout.splitlines() if (self.root / name).exists()}
        self.folders = {str(parent) for name in self.files for parent in Path(name).parents}
        self.texts = {name: (self.root / name).read_text() for name in self.files if name.endswith(".md")}

    def problems(self) -> Iterator[str]:
        for name, text in sorted(self.texts.items()):
            yield from self._links(name, text)
            yield from self._make_commands(name, text)
            yield from self._diagrams(name, text)
            yield from self._file_maps(name, text)
        yield from self._folder_docs()
        yield from self._llms_txt()
        yield from self._unreachable()

    def _links(self, name: str, text: str) -> Iterator[str]:
        for link in self._local_links(text):
            target, _, anchor = link.partition("#")
            path = self._relative(name, target)
            if path not in self.files and path not in self.folders:
                yield f"{name}: broken link {link}"
            elif anchor and path in self.texts and anchor not in anchors(self.texts[path]):
                yield f"{name}: no heading for {link}"

    @staticmethod
    def _local_links(text: str) -> Iterator[str]:
        for link in LINK.findall(FENCED.sub("", text)):
            if not re.match(r"[a-z]+:", link):
                yield link

    def _unreachable(self) -> Iterator[str]:
        reached: set[str] = set()
        todo = [name for name in ROOT_DOCS if name in self.texts]
        while todo:
            name = todo.pop()
            if name in reached:
                continue
            reached.add(name)
            for link in self._local_links(self.texts[name]):
                path = self._relative(name, link.partition("#")[0])
                if path in self.texts:
                    todo.append(path)
        for name in sorted(set(self.texts) - reached - UNREACHABLE_OK):
            yield f"{name}: not reachable from README.md or AGENTS.md"

    def _relative(self, name: str, target: str) -> str:
        if not target:
            return name
        path = (self.root / name).parent.joinpath(target).resolve()
        return str(path.relative_to(self.root)) if path.is_relative_to(self.root) else target

    def _make_commands(self, name: str, text: str) -> Iterator[str]:
        for folder, target in MAKE.findall(text):
            candidates = (self.root / folder, (self.root / name).parent / folder)
            existing = next((path for path in candidates if path.is_dir()), None)
            if existing is None:  # a placeholder, or a path relative to a `cd` in the example
                continue
            makefile = existing / "Makefile"
            if not makefile.exists() or not self._has_target(makefile, target):
                yield f"{name}: `make -C {folder} {target}` does not exist"

    @staticmethod
    def _has_target(makefile: Path, target: str) -> bool:
        rules = re.findall(r"^([\w.\- ]+):(?!=)", makefile.read_text(), re.M)
        return any(target in rule.split() for rule in rules)

    @staticmethod
    def _diagrams(name: str, text: str) -> Iterator[str]:
        for diagram in MERMAID.findall(text):
            is_sequence = diagram.lstrip().startswith("sequenceDiagram")
            mistake = sequence_mistake if is_sequence else flowchart_mistake
            for line in diagram.splitlines():
                if reason := mistake(line):
                    yield f"{name}: Mermaid {reason}: {line.strip()}"

    def _file_maps(self, name: str, text: str) -> Iterator[str]:
        for drawing in FENCED.findall(text):
            if "── " not in drawing:
                continue
            root, paths = file_map(drawing.partition("\n")[2])
            folders = (self._relative(name, "."), self._relative(name, root), root)
            for path in paths:
                if not any(self._exists(folder, path) for folder in folders):
                    yield f"{name}: the file map names {path}, which does not exist"

    def _exists(self, folder: str, path: str) -> bool:
        full = self._relative(f"{folder}/README.md", path)
        return full in self.files or full in self.folders

    def _components(self) -> list[Component]:
        return list(load(self.root / "ci" / "components.toml").components.values())

    def _folder_docs(self) -> Iterator[str]:
        root_readme = self.texts.get("README.md", "")
        extra = [folder for folder in DOC_FOLDERS if folder in self.folders]
        for folder in [component.path for component in self._components()] + extra:
            for doc in DOCS:
                path = f"{folder}/{doc}"
                if path not in self.files:
                    yield f"{path}: missing"
                elif path not in root_readme:
                    yield f"README.md: does not link {path}"

    def _llms_txt(self) -> Iterator[str]:
        if LLMS not in self.files:
            yield f"{LLMS}: missing"
            return
        below, own = named_folders((self.root / LLMS).read_text())
        for component in self._components():
            path = component.path
            if path in own or path in below or any(path.startswith(f"{folder}/") for folder in below):
                continue
            above = f", or a folder above it such as {path.split('/')[0]}/" if "/" in path else ""
            yield f"{LLMS}: component {component.name} is not named: add a link to {path}/README.md{above}"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    problems = list(DocsChecker(parser.parse_args().root).problems())
    for problem in problems:
        print(problem)
    print(f"check_docs: {len(problems)} problem(s)", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
