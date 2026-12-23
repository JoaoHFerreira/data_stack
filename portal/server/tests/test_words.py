import pytest

from portal_server.words import rule_text, schedule_text


@pytest.mark.parametrize(
    ("cron", "text"),
    [
        ("17 2 * * *", "Every day at 02:17 UTC"),
        ("*/15 * * * *", "Every 15 minutes"),
        ("0 6 * * 1", "Every Monday at 06:00 UTC"),
        ("0 6 * * 1-5", "0 6 * * 1-5"),
        ("0 6 1 * *", "0 6 1 * *"),
        ("@daily", "@daily"),
        (None, "Only when somebody starts it"),
    ],
)
def test_a_schedule_is_a_sentence_only_when_it_is_simple(cron, text):
    assert schedule_text(cron) == text


@pytest.mark.parametrize(
    ("tables", "text"),
    [
        (["silver/shop/orders"], "When orders are new"),
        (["silver/shop/orders", "gold/shop/daily_sales"], "When orders and daily sales are new"),
        (["silver/a/b", "silver/a/c_d", "silver/a/e"], "When b, c d and e are new"),
    ],
)
def test_a_pipeline_that_waits_for_tables_says_which(tables, text):
    assert schedule_text(None, tables) == text


@pytest.mark.parametrize(
    ("rule", "text"),
    [
        ({"type": "unique", "columns": ["a", "b"]}, "a, b: never twice"),
        ({"type": "range", "column": "a", "min": 0}, "a: at least 0"),
        ({"type": "range", "column": "a", "min": 0, "max": 9}, "a: at least 0 and at most 9"),
        ({"type": "accepted_values", "column": "a", "values": ["x", 1]}, "a: one of x, 1"),
        ({"type": "regex", "column": "a", "pattern": "^x"}, "a: looks like ^x"),
        ({"type": "expression", "name": "has_date", "expression": "a > 1"}, "Has date: a > 1"),
        ({"type": "expression", "expression": "a > 1"}, "Rule: a > 1"),
        ({"type": "new_rule", "column": "a"}, "a: new_rule"),
    ],
)
def test_rules_in_words(rule, text):
    assert rule_text(rule) == text
