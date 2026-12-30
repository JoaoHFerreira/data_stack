"""The mistakes in a file of analytics/apis, and the promises to the applications that use it."""

from __future__ import annotations

import subprocess
from datetime import date, timedelta

import pytest
import yaml

from data_api.__main__ import prepared
from data_api.check import main
from data_api.files import read_apis
from data_api.promise import CompareError, broken, of_commit, of_files

SALES = "analytics/apis/commerce/sales.yaml"
TODAY = date(2027, 1, 4)
TRINO = {"PORTAL_TRINO_URL": "http://localhost:1"}


def change(root, path=SALES, **values):
    """`version` changes the first version, everything else the file."""
    file = root / path
    content = yaml.safe_load(file.read_text())
    content["versions"][0] |= values.pop("version", {})
    file.write_text(yaml.safe_dump(content | values))


SECOND = {"version": 2, "numbers": ["number_of_orders"], "split_by": ["day"]}
FIRST = {**SECOND, "version": 1}


@pytest.mark.parametrize(
    ("values", "why"),
    [
        ({"owner": "nobody"}, "owner nobody is not known"),
        ({"title": " "}, "title: "),
        ({"secret": "x"}, "secret: Extra inputs"),
        ({"table": "silver/commerce/customers"}, "is not a described gold table"),
        (
            {"version": {"numbers": ["net_amount"]}},
            "version 1: net_amount is not a shared number of this table",
        ),
        ({"version": {"numbers": ["on_time_share"]}}, "on_time_share is not a shared number of this table"),
        ({"version": {"numbers": ["net_sales", "net_sales"]}}, "net_sales is there twice"),
        ({"version": {"numbers": []}}, "versions.0.numbers: "),
        ({"version": {"split_by": ["currency", "orders"]}}, "orders is not a name or a date"),
        ({"version": {"split_by": ["currency", "_gold_processed_at"]}}, "_gold_processed_at is not a name"),
        ({"version": {"split_by": ["day"]}}, "money must have currency"),
        ({"version": {"last_day": date(2027, 9, 1)}}, "old_since and last_day belong together"),
        ({"version": {"old_since": date(2027, 9, 1), "last_day": date(2027, 9, 1)}}, "must be after"),
        ({"version": {"old_since": date(2027, 1, 1), "last_day": date(2027, 9, 1)}}, "is the newest one"),
        ({"versions": [FIRST, FIRST]}, "a version is there twice"),
    ],
)
def test_a_mistake_in_a_file_is_named_and_stops_the_start(real, values, why):
    change(real, **values)
    apis, mistakes = read_apis(real)
    assert apis == {}
    assert any(why in mistake for mistake in mistakes), mistakes
    assert all(mistake.startswith("commerce/sales.yaml: ") for mistake in mistakes)
    with pytest.raises(SystemExit, match="sales.yaml"):
        prepared({**TRINO, "DATA_API_REPOSITORY": str(real)})


def test_a_number_with_a_mistake_stops_the_api(real):
    path = real / "analytics/metrics/commerce/net_sales.yaml"
    path.write_text(path.read_text().replace("sum(net_amount)", "avg(net_amount)"))
    _, (mistake,) = read_apis(real)
    assert "net_sales cannot be asked: its file has a mistake" in mistake


def test_a_split_that_one_of_the_numbers_does_not_allow(real):
    path = real / "analytics/metrics/commerce/net_sales.yaml"
    path.write_text(path.read_text().replace("channel, ", ""))
    _, (mistake,) = read_apis(real)
    assert "net_sales may not be split by channel" in mistake


@pytest.mark.parametrize("name", ["sales.yaml", "commerce/Sales.yaml", "commerce/sales.yml"])
def test_a_file_at_another_place_is_not_left_out_in_silence(real, name):
    (real / "analytics/apis" / name).write_text("x: 1")
    assert any("<domain>/<name>.yaml" in mistake for mistake in read_apis(real)[1])


@pytest.mark.parametrize("text", ["", "[1", "- 1"])
def test_a_file_that_cannot_be_read(real, text):
    (real / SALES).write_text(text)
    assert read_apis(real)[1]


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "example.com"])
def test_it_listens_only_on_this_computer(host):
    with pytest.raises(SystemExit, match="without keys everybody could ask"):
        prepared({**TRINO, "DATA_API_HOST": host})


def test_it_needs_a_query_engine():
    with pytest.raises(SystemExit, match="no query engine"):
        prepared({})
    app, host, port = prepared(TRINO)
    assert (app.title, host, port) == ("Data API", "127.0.0.1", 8200)


# ------------------------------------------------------------------ promises
def git(root, *command):
    identity = ("-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false")
    subprocess.run(["git", "-C", root, *identity, *command], check=True, capture_output=True)


@pytest.fixture
def released(real):
    git(real, "init", "--quiet")
    git(real, "add", ".")
    git(real, "commit", "--quiet", "--message", "released")
    return real


def lost(root, today=TODAY):
    return list(broken(of_commit(root, "HEAD"), of_files(root), today))


def test_nothing_is_lost_when_something_is_added(released):
    change(released, version={"numbers": ["order_value", "net_sales", "number_of_orders"]})
    change(
        released,
        title="Other words",
        versions=[yaml.safe_load((released / SALES).read_text())["versions"][0], SECOND],
    )
    assert lost(released) == []


@pytest.mark.parametrize(
    ("version", "why"),
    [
        ({"numbers": ["net_sales", "order_value"]}, "number_of_orders is gone"),
        ({"split_by": ["day", "currency"]}, "channel is gone"),
        ({"version": 2}, "is gone before its last day"),
        ({"last_day": TODAY + timedelta(days=89), "old_since": TODAY}, "must be 2027-04-04 or later"),
    ],
)
def test_what_an_application_would_lose(released, version, why):
    change(released, version=version)
    (message,) = lost(released)
    assert message.startswith("commerce/sales version 1: ")
    assert why in message


def test_a_file_that_is_gone_a_new_unit_and_a_new_type_are_found(released):
    path = released / "analytics/metrics/commerce/net_sales.yaml"
    path.write_text(path.read_text().replace("unit: amount", "unit: share"))
    table = released / "analytics/tables/gold/commerce/daily_sales.yaml"
    table.write_text(
        table.read_text().replace("name: channel\n    type: varchar", "name: channel\n    type: bigint")
    )
    assert lost(released) == [
        "commerce/sales version 1: net_sales was amount and is now share",
        "commerce/sales version 1: channel was varchar and is now bigint",
    ]
    (released / SALES).unlink()
    assert lost(released) == ["commerce/sales version 1: is gone before its last day"]


def test_an_old_version_may_go_after_its_last_day_and_not_before(released):
    end = TODAY + timedelta(days=90)
    change(released, version={"old_since": TODAY, "last_day": end})
    assert lost(released) == []
    git(released, "commit", "--quiet", "--all", "--message", "announced")
    change(released, version={"last_day": end - timedelta(days=1)})
    assert "cannot be earlier" in lost(released)[0]
    change(released, versions=[SECOND])
    assert lost(released, end) == ["commerce/sales version 1: is gone before its last day"]
    assert lost(released, end + timedelta(days=1)) == []


def test_a_commit_that_cannot_be_read_is_never_no_mistake(released, capsys):
    with pytest.raises(CompareError):
        of_commit(released, "HEAD^1")
    assert main(["--since", "HEAD^1"], released) == 2
    assert "cannot compare with HEAD^1" in capsys.readouterr().err


def test_a_promise_whose_unit_nobody_knows_is_never_no_mistake(released):
    git(released, "rm", "--quiet", "analytics/metrics/commerce/net_sales.yaml")
    git(released, "commit", "--quiet", "--message", "broken")
    with pytest.raises(CompareError, match="nothing says what net_sales is"):
        lost(released)


def test_the_command_says_what_is_wrong(released, capsys):
    assert main(["--since", "HEAD"], released) == 0
    assert "0 mistake(s) in 1 API(s), compared with HEAD\n" in capsys.readouterr().out
    change(released, version={"numbers": ["net_sales", "order_value"]})
    assert main(["--since", "HEAD"], released) == 1
    assert "number_of_orders is gone" in capsys.readouterr().out
    (released / SALES).unlink()
    assert main(["--since", "HEAD"], released) == 1
    assert main([], released) == 2
