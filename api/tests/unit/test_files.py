"""The mistakes in a file of analytics/apis, and the promises to the applications that use it."""

from __future__ import annotations

import shutil
import subprocess
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml
from fastapi.testclient import TestClient
from portal_server.api_checks import read_apis

from data_api.__main__ import prepared
from data_api.check import main
from data_api.promise import CompareError, broken, of_commit, of_files

SALES = "analytics/apis/commerce/sales.yaml"
TODAY = date(2027, 1, 4)
GONE = "is gone. Also after its last day it stays: its address must never mean something else"
TRINO = {"PORTAL_TRINO_URL": "http://localhost:1"}


def change(root, path=SALES, **values):
    """`version` changes the first version, everything else the file."""
    file = root / path
    content = yaml.safe_load(file.read_text())
    content["versions"][0] |= values.pop("version", {})
    file.write_text(yaml.safe_dump(content | values))


SECOND = {"version": 2, "numbers": ["number_of_orders"], "split_by": ["day"]}
FIRST = {**SECOND, "version": 1}
END = {"old_since": date(2027, 2, 1), "last_day": date(2027, 9, 1)}
LATER = {**END, "last_day": date(2027, 9, 2)}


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
        ({"versions": [FIRST, {**SECOND, **END}]}, "version 1 goes on after the newest one"),
        ({"versions": [{**FIRST, **LATER}, {**SECOND, **END}]}, "version 1 goes on after the newest one"),
        ({"instead": "commerce/other"}, "instead is only for an API that ends"),
        ({"instead": "commerce/other", "version": END}, "instead: commerce/other is not an API"),
        ({"instead": "commerce/sales", "version": END}, "instead: commerce/sales is this API itself"),
        ({"versions": [FIRST, FIRST]}, "a version is there twice"),
    ],
)
def test_a_mistake_in_a_file_is_named_and_stops_the_start(real, values, why):
    change(real, **values)
    apis, mistakes = read_apis(real, TODAY)
    assert apis == {}
    assert any(why in mistake for mistake in mistakes), mistakes
    assert all(mistake.startswith("commerce/sales.yaml: ") for mistake in mistakes)
    with pytest.raises(SystemExit, match="sales.yaml"):
        prepared({**TRINO, "DATA_API_REPOSITORY": str(real)})


def test_a_number_with_a_mistake_stops_the_api(real):
    path = real / "analytics/metrics/commerce/net_sales.yaml"
    path.write_text(path.read_text().replace("sum(net_amount)", "avg(net_amount)"))
    _, (mistake,) = read_apis(real, TODAY)
    assert "net_sales cannot be asked: its file has a mistake" in mistake


def test_a_split_that_one_of_the_numbers_does_not_allow(real):
    path = real / "analytics/metrics/commerce/net_sales.yaml"
    path.write_text(path.read_text().replace("channel, ", ""))
    _, (mistake,) = read_apis(real, TODAY)
    assert "net_sales may not be split by channel" in mistake


@pytest.mark.parametrize("name", ["sales.yaml", "commerce/Sales.yaml", "commerce/sales.yml"])
def test_a_file_at_another_place_is_not_left_out_in_silence(real, name):
    (real / "analytics/apis" / name).write_text("x: 1")
    assert any("<domain>/<name>.yaml" in mistake for mistake in read_apis(real, TODAY)[1])


@pytest.mark.parametrize("text", ["", "[1", "- 1"])
def test_a_file_that_cannot_be_read(real, text):
    (real / SALES).write_text(text)
    assert read_apis(real, TODAY)[1]


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "example.com"])
def test_it_listens_only_on_this_computer(host):
    with pytest.raises(SystemExit, match="without keys everybody could ask"):
        prepared({**TRINO, "DATA_API_HOST": host})


def test_it_needs_a_query_engine():
    with pytest.raises(SystemExit, match="no query engine"):
        prepared({})
    app, host, port = prepared(TRINO)
    assert (app.title, host, port) == ("Data API", "127.0.0.1", 8200)


def test_it_asks_trino_with_a_user_of_its_own():
    asked = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            asked.append(self.headers["X-Trino-User"])
            self.send_error(500)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        app, *_ = prepared({"PORTAL_TRINO_URL": f"http://127.0.0.1:{server.server_port}"})
        answer = TestClient(app, base_url="http://localhost").get(
            "/data/commerce/sales/v1?numbers=net_sales&currency=BRL"
        )
    finally:
        server.shutdown()
        server.server_close()
    assert answer.status_code == 503
    assert set(asked) == {"data-api"}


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
    return list(broken(of_commit(root, "HEAD", today), of_files(root, today), today))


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
        (
            {"version": 2},
            GONE,
        ),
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
    assert lost(released) == [f"commerce/sales version 1: {GONE}"]


def commit(root):
    git(root, "add", "--all")
    git(root, "commit", "--quiet", "--message", "next")


def copy(root, name, **values):
    """Another API, with only the second version of the first one."""
    (root / f"analytics/apis/{name}.yaml").write_text((root / SALES).read_text())
    change(root, f"analytics/apis/{name}.yaml", versions=[{**SECOND, **values.pop("version", {})}], **values)


NINETY = TODAY + timedelta(days=90)
AFTER = NINETY + timedelta(days=1)
ENDS = {"old_since": TODAY, "last_day": NINETY}


@pytest.fixture
def ending(released):
    """The whole API ends after ninety days, and everybody was told."""
    change(released, version=ENDS)
    assert lost(released) == []
    commit(released)
    return released


def test_an_end_that_was_announced_comes_no_earlier_and_can_be_taken_back(ending):
    change(ending, version={"last_day": NINETY - timedelta(days=1)})
    assert "cannot be earlier" in lost(ending)[0]
    change(ending, version={"last_day": AFTER})
    assert lost(ending) == []
    change(ending, version={"old_since": None, "last_day": None})
    assert lost(ending, NINETY) == []
    commit(ending)
    change(ending, version={"old_since": NINETY, "last_day": NINETY + timedelta(days=89)})
    assert "must be 2027-07-03 or later" in lost(ending, NINETY)[0]


@pytest.mark.parametrize("day", [TODAY, NINETY, AFTER])
def test_a_version_stays_in_its_file_for_good(ending, day):
    change(ending, versions=[SECOND])
    (message,) = lost(ending, day)
    assert message == f"commerce/sales version 1: {GONE}"
    (ending / SALES).unlink()
    (message,) = lost(ending, day)
    assert message == f"commerce/sales version 1: {GONE}"


@pytest.mark.parametrize(
    "version",
    [
        {"old_since": None, "last_day": None},
        {"last_day": AFTER + timedelta(days=90)},
        {"last_day": NINETY - timedelta(days=1)},
        {"numbers": ["net_sales", "order_value", "number_of_orders"]},
    ],
)
def test_a_version_that_has_ended_does_not_come_back(ending, version):
    change(ending, version=version)
    assert lost(ending, AFTER) == [
        "commerce/sales version 1: ended on 2027-04-04, so it stays as it was. Make a new version"
    ]


def test_after_the_end_the_words_may_change_and_a_new_version_may_come(ending):
    first = yaml.safe_load((ending / SALES).read_text())["versions"][0]
    change(ending, title="Old sales", owner="somebody else", table="gold/commerce/gone")
    assert (read_apis(ending, AFTER)[1], lost(ending, AFTER)) == ([], [])
    change(ending, owner="data-team", table="gold/commerce/daily_sales", versions=[first, SECOND])
    assert (read_apis(ending, AFTER)[1], lost(ending, AFTER)) == ([], [])


def test_the_table_and_the_numbers_of_an_api_that_has_ended_may_go(ending):
    copy(ending, "commerce/orders")
    commit(ending)
    for name in ("net_sales", "order_value"):
        (ending / f"analytics/metrics/commerce/{name}.yaml").unlink()
    assert lost(ending, AFTER) == []
    commit(ending)
    assert lost(ending, AFTER) == [], "also when the other commit has no numbers any more"
    apis, mistakes = read_apis(ending, AFTER)
    assert (sorted(apis), mistakes) == (["commerce/orders", "commerce/sales"], [])
    assert read_apis(ending, NINETY)[1], "one day earlier they were needed"
    # Without any table there is nobody left who owns one.
    (ending / "analytics/apis/commerce/orders.yaml").unlink()
    shutil.rmtree(ending / "analytics/tables")
    assert read_apis(ending, AFTER)[1] == []


def test_the_program_starts_with_an_api_whose_table_is_gone_and_gives_the_others(real):
    copy(real, "commerce/orders")
    over = {"old_since": date(2026, 6, 1), "last_day": date(2026, 9, 30)}
    change(real, table="gold/commerce/gone", owner="gone", instead="commerce/orders", version=over)
    app, _, _ = prepared({**TRINO, "DATA_API_REPOSITORY": str(real)})
    client = TestClient(app, base_url="http://localhost")
    assert client.get("/data/commerce/sales/v1").status_code == 410
    answer = client.get("/data/commerce/orders/v2?numbers=number_of_orders")
    assert answer.status_code == 503, "it asked the engine, which is not there"


def test_what_to_use_instead_must_go_on_for_longer_when_somebody_writes_it(ending):
    copy(ending, "commerce/orders", version={"old_since": TODAY, "last_day": NINETY})
    copy(ending, "commerce/other", version={"old_since": TODAY, "last_day": AFTER})
    commit(ending)
    why = "commerce/sales: instead: commerce/orders ends on 2027-04-04, which is not later than this API"
    change(ending, instead="commerce/orders")
    assert lost(ending) == lost(ending, AFTER) == [why]
    change(ending, instead="commerce/other")
    assert lost(ending) == []
    commit(ending)
    much_later = AFTER + timedelta(days=1000)
    assert (lost(ending, much_later), read_apis(ending, much_later)[1]) == ([], []), "time is no mistake"
    change(ending, title="Other words")
    assert lost(ending, much_later) == []
    change(ending, version={"last_day": AFTER})
    assert lost(ending) == [why.replace("orders", "other").replace("04-04", "04-05")]


def test_a_circle_is_a_mistake_in_each_file_that_is_in_it(ending):
    copy(ending, "commerce/orders", version=ENDS, instead="commerce/sales")
    copy(ending, "commerce/other", version=ENDS, instead="commerce/orders")
    assert read_apis(ending, TODAY)[1] == []
    change(ending, instead="commerce/orders")  # The third one only leads into the circle.
    assert read_apis(ending, TODAY)[1] == [
        "commerce/orders.yaml: instead: commerce/sales leads back to this API",
        "commerce/sales.yaml: instead: commerce/orders leads back to this API",
    ]


def test_a_commit_that_cannot_be_read_is_never_no_mistake(released, capsys):
    with pytest.raises(CompareError):
        of_commit(released, "HEAD^1", TODAY)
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


def test_an_api_may_be_stopped_and_go_on_at_any_time(released, capsys):
    before = (released / SALES).read_text()
    change(released, stopped="The refunds of June are missing.")
    assert main(["--since", "HEAD"], released) == 0
    assert "commerce/sales is stopped: The refunds of June are missing.\n" in capsys.readouterr().out
    git(released, "commit", "--quiet", "--all", "--message", "stopped")
    # While it is stopped it still may lose nothing.
    change(released, version={"numbers": ["net_sales", "order_value"]})
    assert main(["--since", "HEAD"], released) == 1
    capsys.readouterr()
    (released / SALES).write_text(before)
    assert main(["--since", "HEAD"], released) == 0
    assert "is stopped" not in capsys.readouterr().out


@pytest.mark.parametrize("line", ["stopped:", "stopped: ''", "stopped: true", f"stopped: {'x' * 301}"])
def test_a_stop_without_a_reason_is_a_mistake_and_not_an_api_that_goes_on(real, line):
    file = real / SALES
    file.write_text(f"{file.read_text()}{line}\n")
    (mistake,) = read_apis(real, TODAY)[1]
    assert "stopped" in mistake
