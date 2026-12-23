"""Policy test: somebody is told about a newer version of every image of others that a chart runs.

Dependabot's helm updater reads `image: {repository: ..., tag: ...}` of values.yaml. With a
`registry:` it asks that host, and it blocks "docker.io". A date tag (MinIO) is no version for it;
ci/scripts/newer_image_tags.py watches those.
"""

import fnmatch
import re
from datetime import UTC, datetime, timedelta

import newer_image_tags
import pytest
import yaml
from conftest import ROOT
from registry import load as load_registry

CHARTS = ROOT / "k8s" / "charts"
OURS = {image for component in load_registry().enabled() for image in component.images}
# What Dependabot can order: 16, 8.0, 0.25.0, v0.66.1.1, 3.12-slim.
VERSION_TAG = re.compile(r"v?\d+(\.\d+)*(-[a-z]+)?")
NOW = datetime(2020, 1, 1, tzinfo=UTC)  # in the past: main() reads the real clock


def children(values):
    if isinstance(values, dict):
        return values.items()
    return ((str(index), item) for index, item in enumerate(values)) if isinstance(values, list) else ()


def images(values, path=()):
    """(path, mapping or string) of everything in chart values that names an image."""
    if isinstance(values, dict) and "repository" in values:
        yield path, values
    for key, value in children(values):
        if key == "image" and isinstance(value, str):
            yield (*path, key), value
        else:
            yield from images(value, (*path, key))


def our_problems(where, image):
    if image.get("registry") == "":
        return []
    return [f'{where}: our image {image["repository"]} needs `registry: ""`, or it is Docker Hub\'s']


def their_problems(path, image):
    where, repository, tag = ".".join(path), image["repository"], image.get("tag")
    known = isinstance(tag, str) and any(p.fullmatch(tag) for p in (VERSION_TAG, newer_image_tags.DATE_TAG))
    broken = {
        f"{repository} names a registry, so Dependabot asks that host": "registry" in image,
        "Dependabot edits only a mapping under the key `image`": path[-1] != "image",
        f"{repository} holds a host; only Docker Hub is looked up": "." in repository.split("/")[0],
        f"nobody can tell whether {tag!r} of {repository} is old": not known,
    }
    return [f"{where}: {problem}" for problem, found in broken.items() if found]


def problems_of(path, image) -> list[str]:
    if isinstance(image, dict):
        if image["repository"] in OURS:
            return our_problems(".".join(path), image)
        return their_problems(path, image)
    if image.partition(":")[0] in OURS:
        return []
    return [f"{'.'.join(path)}: write {image} as {{repository: ..., tag: ...}}"]


def unwatched(values) -> list[str]:
    """Why an image of a values.yaml would get no proposal of a newer version, or would not run."""
    return [problem for path, image in images(values) for problem in problems_of(path, image)]


def third_party(values):
    """(path, mapping) of every image that is not ours."""
    return [
        (path, image)
        for path, image in images(values)
        if isinstance(image, dict) and image["repository"] not in OURS
    ]


def theirs_of_all_charts():
    return [
        (file, image)
        for file in values_files("values.yaml")
        for _, image in third_party(yaml.safe_load(file.read_text()))
    ]


def values_files(pattern):
    return sorted(CHARTS.glob(f"*/{pattern}"))


@pytest.mark.parametrize("file", values_files("values.yaml"), ids=lambda file: file.parent.name)
def test_every_image_of_others_is_watched(file):
    assert not unwatched(yaml.safe_load(file.read_text()))


@pytest.mark.parametrize(
    "file", values_files("values-*.yaml"), ids=lambda file: f"{file.parent.name}-{file.stem}"
)
def test_no_environment_runs_another_image_of_others(file):
    """Dependabot reads values.yaml only."""
    defaults = yaml.safe_load((file.parent / "values.yaml").read_text())
    theirs = {path for path, _ in third_party(defaults)}

    def set_paths(values, path=()):
        if isinstance(values, dict):
            for key, value in values.items():
                if key in {"registry", "repository", "tag", "digest"}:
                    yield path
                yield from set_paths(value, (*path, key))

    assert not theirs & set(set_paths(yaml.safe_load(file.read_text())))


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        ("image: {registry: docker.io, repository: postgres, tag: '16'}", "names a registry"),
        ("clientImage: {repository: pgsty/mc, tag: '1.0'}", "under the key `image`"),
        ("image: {repository: quay.io/some/app, tag: '1.0'}", "holds a host"),
        ("image: {repository: nginx, tag: latest}", "nobody can tell"),
        ("image: {repository: postgres, tag: 16}", "nobody can tell"),
        ("image: docker.io/postgres:16", "write docker.io/postgres:16 as"),
        ("image: {repository: cdc-applier, tag: dev}", 'needs `registry: ""`'),
    ],
)
def test_a_form_that_nobody_watches_is_found(values, problem):
    assert any(problem in line for line in unwatched(yaml.safe_load(values)))


def test_dependabot_does_not_ignore_an_image_of_the_charts():
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    [helm] = [update for update in config["updates"] if update["package-ecosystem"] == "helm"]
    assert "/k8s/charts/*" in helm["directories"]
    # An entry with `versions` or `update-types` holds back some versions only.
    ignored = [rule["dependency-name"] for rule in helm["ignore"] if set(rule) == {"dependency-name"}]
    names = {image["repository"] for _, image in theirs_of_all_charts()}
    assert names  # an empty set would pass
    assert not [name for name in names if any(fnmatch.fnmatchcase(name, pattern) for pattern in ignored)]


def test_the_scheduled_check_reads_every_date_tag():
    """It reads the files without a YAML library: it has to find what YAML finds."""
    in_yaml = {
        (file.relative_to(ROOT).as_posix(), image["repository"], image["tag"])
        for file, image in theirs_of_all_charts()
        if newer_image_tags.DATE_TAG.fullmatch(str(image["tag"]))
    }
    assert in_yaml
    assert set(newer_image_tags.chart_images(ROOT)) == in_yaml


def hub(*names, days_old=30):
    """A Docker Hub answer in two pages."""
    pushed = (NOW - timedelta(days=days_old)).isoformat()
    tags = [{"name": name, "tag_last_pushed": pushed} for name in names]
    pages = {"first": {"results": tags[:1], "next": "second"}, "second": {"results": tags[1:], "next": None}}
    return lambda url: pages["second" if url == "second" else "first"]


OLD = "RELEASE.2029-01-01T00-00-00Z"
NEW = "RELEASE.2029-02-01T00-00-00Z"


@pytest.fixture
def chart(tmp_path):
    folder = tmp_path / "k8s" / "charts" / "minio"
    folder.mkdir(parents=True)
    comment = f"# repository: old/one, tag: {OLD}\n"
    (folder / "values.yaml").write_text(comment + f"image: {{repository: pgsty/mc, tag: {OLD}}}\n")
    return tmp_path


def test_a_newer_tag_is_reported(chart):
    [line] = newer_image_tags.newer(chart, hub(OLD, NEW), NOW)
    assert line == f"k8s/charts/minio/values.yaml: pgsty/mc:{OLD} has a newer tag, {NEW}"


def test_the_current_tag_is_not_reported_and_other_tags_do_not_count(chart):
    fetch = hub(OLD, "RELEASE.2028-01-01T00-00-00Z", f"{NEW}-arm64", "latest")
    assert newer_image_tags.newer(chart, fetch, NOW) == []


def test_a_release_of_the_last_days_waits(chart):
    fresh, settled = hub(NEW, days_old=1), hub(OLD)
    both = {"first": {"results": fresh("first")["results"] + settled("first")["results"], "next": None}}
    assert newer_image_tags.newer(chart, lambda url: both["first"], NOW) == []


@pytest.mark.parametrize(("tags", "code"), [((OLD,), 0), ((OLD, NEW), 1), (("latest",), 2)])
def test_exit_code(chart, tags, code, capsys):
    assert newer_image_tags.main(["--root", str(chart)], fetch=hub(*tags)) == code


def test_a_docker_hub_that_does_not_answer_is_not_up_to_date(chart, capsys):
    def fails(url):
        raise OSError("no route")

    assert newer_image_tags.main(["--root", str(chart)], fetch=fails) == 2
