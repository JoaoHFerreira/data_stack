"""An API that somebody asked for, on the tables of this repository. A person's words never become YAML."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from portal_server.api_checks import mistakes_in
from portal_server.api_files import parse
from portal_server.catalog import read_catalog
from portal_server.give_data import FINE, plan
from portal_server.requests import GiveData, Platform, RequestError

ROOT = Path(__file__).parents[3]
TODAY = date(2026, 12, 30)
SALES = "gold-commerce-daily-sales"
ASKED = {
    "version": 1,
    "kind": "give-data",
    "domain": "commerce",
    "name": "sales_per_country",
    "title": "Sales per country",
    "meaning": "What was sold in each country.",
    "owner": "data-team",
    "table": SALES,
    "numbers": ["net_sales", "number_of_orders"],
    "splitBy": ["day", "currency", "country"],
    "purpose": "The website shows it",
}


@pytest.fixture(scope="module")
def catalog():
    return read_catalog(ROOT)


@pytest.fixture
def copy(tmp_path):
    """The real files, where a new one does no harm."""
    for place in ("airflow", "analytics", "docs", "processors", "quality"):
        (tmp_path / place).symlink_to(ROOT / place)
    (tmp_path / "analytics").unlink()
    (tmp_path / "analytics").mkdir()
    for path in (ROOT / "analytics").iterdir():
        if path.name != "apis":
            (tmp_path / "analytics" / path.name).symlink_to(path)
    (tmp_path / "analytics/apis/commerce").mkdir(parents=True)
    return tmp_path


def platform(catalog, tables=None, root=ROOT):
    return Platform(
        root=root,
        tables=catalog["tables"] if tables is None else tables,
        owners=catalog["owners"],
        domains=catalog["domains"],
        source_tables=list,
        writer=None,
    )


def made(catalog, **more):
    return plan(GiveData.model_validate({**ASKED, **more}), platform(catalog))


def checked(copy, change):
    (file,) = change.files
    (copy / file.path).write_text(file.content)
    return mistakes_in(copy, [file.path], TODAY)


def test_the_file_is_one_that_ci_accepts(catalog, copy):
    change = made(catalog)
    (file,) = change.files
    assert (file.path, change.title) == (
        "analytics/apis/commerce/sales_per_country.yaml",
        "New API: Sales per country",
    )
    assert file.content == (
        "# Numbers for applications, at /data/commerce/sales_per_country/v1. Format: api/README.md.\n"
        "title: Sales per country\n"
        "description: What was sold in each country.\n"
        "owner: data-team\n"
        "table: gold/commerce/daily_sales\n"
        "versions:\n"
        "- version: 1\n"
        "  numbers: [net_sales, number_of_orders]\n"
        "  split_by: [day, currency, country]\n"
    )
    assert checked(copy, change) == []


NASTY = 'A: "b" # c\nversions: []\n- [d](https://evil.example) @somebody `e` ${x} {y}'


def test_the_words_of_a_person_stay_words(catalog, copy):
    change = made(catalog, title=NASTY, meaning=NASTY, purpose=NASTY)
    api, mistakes = parse(yaml.safe_load(change.files[0].content))
    assert (mistakes, api.title, api.description) == ([], " ".join(NASTY.split()), " ".join(NASTY.split()))
    assert len(api.versions) == 1 and checked(copy, change) == []
    assert "\n" not in change.title
    shown = "`" + " ".join(NASTY.replace("`", "'").split()) + "`"
    assert change.body.count(shown) == change.body.count("@somebody") == 3


def test_what_it_is_for_is_only_for_the_reviewer(catalog):
    change = made(catalog, purpose="A secret plan")
    assert "A secret plan" in change.body
    assert "A secret plan" not in change.files[0].content + change.title


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"table": "gold-commerce-nothing"}, "is not a gold table that somebody described"),
        ({"table": "silver-commerce-orders"}, "is not a gold table that somebody described"),
        ({"domain": "operations"}, "no domain operations"),
        ({"owner": "Sales team"}, "is not a team yet"),
        ({"name": "sales"}, "There is an API commerce/sales already"),
        ({"numbers": ["on_time_share"]}, "`on_time_share` is not a shared number of Daily sales"),
        ({"numbers": ["net_amount"]}, "`net_amount` is not a shared number"),
    ],
)
def test_what_cannot_be_given_is_refused_in_words(catalog, change, why):
    with pytest.raises(RequestError, match=why):
        made(catalog, **change)


def test_an_api_belongs_to_the_domain_of_its_table(catalog):
    """A builder of one domain cannot publish the table of another one under their own name."""
    both = platform({**catalog, "domains": ["commerce", "operations"]})
    with pytest.raises(RequestError, match="of the domain commerce, so its API is too, not of operations"):
        plan(GiveData.model_validate({**ASKED, "domain": "operations"}), both)


def test_a_hidden_table_looks_like_one_that_does_not_exist(catalog):
    hidden = platform(catalog, [table for table in catalog["tables"] if table["id"] != SALES])
    with pytest.raises(RequestError) as error:
        plan(GiveData.model_validate(ASKED), hidden)
    assert str(error.value) == f"`{SALES}` is not a gold table that somebody described."


def test_the_name_of_an_api_that_has_ended_stays_taken(catalog, copy):
    ended = (
        (ROOT / "analytics/apis/commerce/sales.yaml")
        .read_text()
        .replace("  - version: 1", "  - version: 1\n    old_since: 2025-01-01\n    last_day: 2025-06-01")
    )
    (copy / "analytics/apis/commerce/gone.yaml").write_text(ended)
    with pytest.raises(RequestError, match="or there was one"):
        plan(GiveData.model_validate({**ASKED, "name": "gone"}), platform(catalog, root=copy))


@pytest.mark.parametrize(
    ("change", "mistake"),
    [
        ({"splitBy": ["day"]}, "money must have currency"),
        ({"splitBy": ["day", "currency", "net_amount"]}, "net_amount is not a name or a date"),
        ({"splitBy": ["day", "currency", "day"]}, "day is there twice"),
        ({"numbers": ["net_sales", "net_sales"]}, "net_sales is there twice"),
    ],
)
def test_the_check_of_ci_finds_the_rest(catalog, copy, change, mistake):
    found = checked(copy, made(catalog, **change))
    assert all(each.startswith("commerce/sales_per_country.yaml: ") for each in found)
    assert any(mistake in each for each in found), found


def test_a_mistake_in_the_file_of_somebody_else_is_not_shown(catalog, copy):
    (copy / "analytics/apis/commerce/other.yaml").write_text("title: [")
    assert checked(copy, made(catalog)) == []


@pytest.mark.parametrize(
    ("change", "fine"),
    [
        ({}, False),
        ({"splitBy": ["day", "currency", "channel", "country"]}, True),
        ({"splitBy": ["currency", "customer_id"]}, True),
        ({"table": "one-key", "splitBy": ["day"]}, True),
    ],
)
def test_a_split_that_can_be_one_order_is_said_to_both(catalog, change, fine):
    table = next(table for table in catalog["tables"] if table["id"] == SALES)
    columns = [{**column, "key": column["name"] == "day"} for column in table["columns"]]
    tables = [table, {**table, "id": "one-key", "columns": columns}]
    asked = GiveData.model_validate({**ASKED, **change})
    change = plan(asked, platform(catalog, tables))
    assert (change.warnings, FINE in change.body) == (((FINE,), True) if fine else ((), False))
    assert "keys yet" in change.body


@pytest.mark.parametrize(
    "change",
    [
        {"name": "../../etc"},
        {"name": "Sales"},
        {"domain": "a/b"},
        {"numbers": []},
        {"splitBy": []},
        {"title": " "},
        {"purpose": ""},
        {"formula": "sum(x)"},
        {"version": 2},
    ],
)
def test_a_request_with_another_form_is_not_read(change):
    with pytest.raises(ValidationError):
        GiveData.model_validate({**ASKED, **change})
