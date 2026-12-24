"""One bad file per kind of mistake: each gives exactly one line, and says the nearest right name."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from check_tables import PIPELINES, TABLES, check, main

GOOD = """\
# Files in silver/shop/orders. Format: analytics/README.md.
description: One row per order.
owner: data-team
keys: [order_id]
columns:
  - name: order_id
    type: bigint
    description: Order
  - name: town
    type: varchar
    description: Town it goes to
    personal: true
  - name: total
    type: decimal(12,2)
    description: What the customer pays
"""
PIPELINE = "default_args:\n  owner: data-team\n"
FILE = "silver/shop/orders.yaml"


def repository(tmp_path: Path, files: dict[str, str]) -> tuple[Path, Path]:
    for name, text in {"domains/shop/_defaults.yaml": PIPELINE, **files}.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path / "tables", tmp_path / "domains"


def lines(tmp_path: Path, text: str, name: str = FILE) -> list[str]:
    return [str(mistake) for mistake in check(*repository(tmp_path, {f"tables/{name}": text}))]


def changed(old: str, new: str) -> str:
    assert old in GOOD
    return GOOD.replace(old, new, 1)


def test_a_right_file_has_no_mistake(tmp_path):
    assert lines(tmp_path, GOOD) == []


def test_the_files_of_the_repository_have_no_mistake():
    assert [str(mistake) for mistake in check(TABLES, PIPELINES)] == []


@pytest.mark.parametrize(
    ("old", "new", "line"),
    [
        ("type: varchar", "type: strng", 'column town: type "strng" is not known, did you mean varchar?'),
        ("type: bigint", "type: int", 'column order_id: type "int" is not known, did you mean integer?'),
        (
            "decimal(12,2)",
            "decimal(12, 2)",
            'column total: type "decimal(12, 2)" is not known, did you mean decimal(12,2)?',
        ),
        ("owner: data-team", "owner: dta-team", 'owner "dta-team" is not known, did you mean data-team?'),
        ("keys: [order_id]", "keys: [order]", "key column order does not exist, did you mean order_id?"),
        ("keys: [order_id]", "keys: order_id", "keys must be a list of column names, such as [order_id]"),
        ("keys: [order_id]", "keys: [order_id, order_id]", "key column order_id is named twice"),
        ("name: total", "name: town", "column town: is there twice"),
        ("name: total", "name: Total", 'column Total: the name "Total" must be lower case'),
        ("owner: data-team", "ownr: data-team", 'unknown key "ownr", did you mean owner?'),
        ("personal: true", "persnal: true", 'column town: unknown key "persnal", did you mean personal?'),
        ("personal: true", "personal: maybe", "column town: personal must be true or false"),
        ("    type: bigint", "    typ: bigint", 'column order_id: unknown key "typ", did you mean type?'),
        ("name: order_id", "nmae: order_id", 'column 1: unknown key "nmae", did you mean name?'),
        ("owner: data-team\n", "", "owner is missing"),
        ("    description: Order\n", "", "column order_id: description is missing"),
        (
            "description: Order\n",
            "description:\n",
            "column order_id: description must say in words what the column means",
        ),
        ("description: One row per order.", "description: ''", "description must say in words"),
        ("keys: [order_id]", "keys: [order_id", "not valid YAML, line 5"),
        (
            "silver/shop/orders.",
            "silver/shop/order_items.",
            "the comment at the top says silver/shop/order_items",
        ),
    ],
)
def test_one_mistake_is_one_line(tmp_path, old, new, line):
    (found,) = lines(tmp_path, changed(old, new))
    assert found.startswith(f"{FILE}: ")
    assert line in found
    assert "\n" not in found


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("silver/orders.yaml", "a table file is silver/<domain>/<table>.yaml"),
        ("bronze/shop/orders.yaml", "a table file is silver/<domain>/<table>.yaml"),
        ("silver/shop/Orders.yaml", "a table file is silver/<domain>/<table>.yaml"),
        ("silver/shop/orders.yml", "its name must end in .yaml"),
        ("silver/store/orders.yaml", "the comment at the top says silver/shop/orders"),
    ],
)
def test_a_file_in_the_wrong_place_is_one_line(tmp_path, name, line):
    (found,) = lines(tmp_path, GOOD, name)
    assert found.startswith(f"{name}: ")
    assert line in found


def test_a_gold_table_has_no_personal_column(tmp_path):
    text = changed("silver/shop/orders", "gold/shop/orders")
    assert lines(tmp_path, text, "gold/shop/orders.yaml") == [
        'gold/shop/orders.yaml: column town: unknown key "personal"'
    ]


LIVE = GOOD.replace("keys:", "live: true\nkeys:") + (
    "  - name: _cdc_op\n    type: varchar\n    description: What the last change was\n"
)


def test_a_live_table_says_so_and_has_the_column_of_cdc(tmp_path):
    assert lines(tmp_path, LIVE) == []


@pytest.mark.parametrize(
    ("text", "line"),
    [
        (LIVE.replace("live: true\n", ""), "column _cdc_op is only in a table that CDC keeps up to date"),
        (LIVE.replace("live: true", "live: false"), "column _cdc_op is only in a table that CDC keeps"),
        (LIVE.replace("live: true", "liv: true"), 'unknown key "liv", did you mean live?'),
        (LIVE.replace("live: true", "live: maybe"), "live must be true or false"),
        (LIVE.replace("_cdc_op", "operation"), "live: true, but there is no column _cdc_op"),
    ],
)
def test_a_live_table_that_does_not_say_so_is_a_mistake(tmp_path, text, line):
    """Without the mark it would be registered in Trino as if its files were Parquet."""
    assert line in "\n".join(lines(tmp_path, text))


def test_a_gold_table_is_never_live(tmp_path):
    text = LIVE.replace("silver/shop/orders", "gold/shop/orders").replace("    personal: true\n", "")
    assert lines(tmp_path, text, "gold/shop/orders.yaml") == ['gold/shop/orders.yaml: unknown key "live"']


@pytest.mark.parametrize("text", ["", "- a list\n", "\x00", "keys: [[[\n"])
def test_a_file_that_is_no_description_is_one_line(tmp_path, text):
    assert len(lines(tmp_path, text)) == 1


def test_values_of_the_wrong_kind_are_lines_and_not_a_traceback(tmp_path):
    text = "description: [a]\nowner: {a: 1}\nkeys: [[a]]\ncolumns:\n  - 5\n  - {name: [a], type: 1}\n"
    assert len(lines(tmp_path, text)) == 7


def test_all_mistakes_of_all_files_are_said_at_once(tmp_path):
    bad = changed("type: varchar", "type: strng").replace("data-team", "dta-team")
    other = bad.replace("silver/shop/orders", "silver/shop/refunds")
    tables, pipelines = repository(
        tmp_path, {f"tables/{FILE}": bad, "tables/silver/shop/refunds.yaml": other}
    )
    assert len(check(tables, pipelines)) == 4


def test_a_pipeline_that_cannot_be_read_is_named(tmp_path):
    tables, pipelines = repository(tmp_path, {f"tables/{FILE}": GOOD, "domains/shop/daily.yaml": "a: [\n"})
    (found,) = check(tables, pipelines)
    assert str(found).startswith("shop/daily.yaml (pipeline): not valid YAML")


def run(tmp_path: Path, text: str, *options: str) -> int:
    tables, pipelines = repository(tmp_path, {f"tables/{FILE}": text})
    return main(["--tables", str(tables), "--pipelines", str(pipelines), *options])


def test_the_command_prints_lines_and_fails(tmp_path, capsys):
    assert run(tmp_path, changed("type: varchar", "type: strng")) == 1
    assert capsys.readouterr().out == (
        f'{FILE}: column town: type "strng" is not known, did you mean varchar?\n'
    )


def test_the_command_answers_programs_in_json(tmp_path, capsys):
    assert run(tmp_path, changed("type: varchar", "type: strng"), "--json") == 1
    assert json.loads(capsys.readouterr().out) == {
        "version": 1,
        "files": 1,
        "mistakes": [
            {"file": FILE, "column": "town", "message": 'type "strng" is not known, did you mean varchar?'}
        ],
    }


def test_the_command_succeeds_on_a_right_file(tmp_path, capsys):
    assert run(tmp_path, GOOD) == 0
    assert capsys.readouterr().out == "1 table descriptions: no mistake\n"


def test_a_folder_without_files_does_not_pass(tmp_path):
    assert main(["--tables", str(tmp_path)]) == 2
