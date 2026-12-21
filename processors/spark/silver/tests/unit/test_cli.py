"""CLI contract that needs no JVM: invalid jobs exit 2 with a JSON result line."""

import json

from silver_spark import __version__
from silver_spark.cli import main


def last_line(capsys):
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_invalid_job_exits_2(capsys):
    assert main(["--job-json", '{"version": 1}']) == 2
    result = last_line(capsys)
    assert result["status"] == "invalid" and result["engine"] == "spark" and "source" in result["error"]


def test_bad_arguments_exit_2(capsys):
    assert main(["--nope"]) == 2
    assert last_line(capsys)["status"] == "invalid"


def test_unknown_engine_option(capsys):
    job = {
        "version": 1,
        "source": {"path": "/a/b"},
        "target": {"path": "/a/c"},
        "engine_options": {"spark": {"x": 1}},
    }
    assert main(["--job-json", json.dumps(job)]) == 2
    assert "unknown key" in last_line(capsys)["error"]


def test_version():
    assert __version__ == "1.0.0"
