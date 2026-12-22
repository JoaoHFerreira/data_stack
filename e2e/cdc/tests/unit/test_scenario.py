"""The scenario must fail when CDC does not work: fakes stand for the databases and silver."""

import pytest

from cdc_e2e.scenario import CdcScenario, ScenarioError, reload_signal
from cdc_e2e.sources import SourceRows
from cdc_e2e.tables import CapturedTable

ORDERS = CapturedTable("postgres", "sales.orders", "s3://lake/orders", soft_delete=False)
PAYMENTS = CapturedTable("postgres", "sales.payments", "s3://lake/payments", soft_delete=False)
CUSTOMERS = CapturedTable("postgres", "crm.customers", "s3://lake/customers", soft_delete=True)


class FakeDatabase:
    """One row per table; a statement on a table changes the row's version."""

    def __init__(self, *tables):
        self.versions = dict.fromkeys((table.source for table in tables), 1)
        self.published = set(self.versions)
        self.missed = set()
        self.changed_rows = 1
        self.statements = []

    def execute(self, statement):
        self.statements.append(statement)
        table = next((name for name in self.versions if name in statement), None)
        if statement.startswith("ALTER PUBLICATION"):
            (self.published.remove if " DROP " in statement else self.published.add)(table)
        elif statement.startswith("UPDATE") and table:
            self.versions[table] += 1
            if table not in self.published:
                self.missed.add(table)
        return self.changed_rows

    def read(self, table):
        rows = [{"id": 1, "version": self.versions[table]}]
        return SourceRows(("id",), ("id", "version"), frozenset(), rows)

    @property
    def reload_was_asked(self):
        return any(
            statement.startswith("INSERT INTO public.debezium_signal") for statement in self.statements
        )


class FakeSilver:
    """Copies the source, but not what the publication left out, unless a signal reloads it."""

    def __init__(self, database, copies_everything=False, reload_works=True):
        self.database = database
        self.copies_everything = copies_everything
        self.reload_works = reload_works
        self.soft_deleted = []

    def live_rows(self, table):
        rows = self.database.read(table.source).rows
        is_repaired = self.copies_everything or (self.reload_works and self.database.reload_was_asked)
        if table.source in self.database.missed and not is_repaired:
            return [{**row, "version": 1} for row in rows]
        return rows

    def soft_deleted_rows(self, table):
        return self.soft_deleted


def scenario(database, silver, tables):
    return CdcScenario(tables, {"postgres": database, "mysql": database}, silver, 0, poll_interval=0)


def test_reload_repairs_a_stale_table():
    database = FakeDatabase(ORDERS, PAYMENTS)
    scenario(database, FakeSilver(database), [ORDERS, PAYMENTS]).check_reload()
    assert database.published == {"sales.orders", "sales.payments"}


def test_reload_that_does_nothing_fails():
    database = FakeDatabase(ORDERS, PAYMENTS)
    with pytest.raises(ScenarioError, match=r"sales\.orders, after 0s: 1 values differ"):
        scenario(database, FakeSilver(database, reload_works=False), [ORDERS, PAYMENTS]).check_reload()


def test_reload_of_a_table_that_was_not_stale_fails():
    database = FakeDatabase(ORDERS, PAYMENTS)
    with pytest.raises(ScenarioError, match="a reload would prove nothing"):
        scenario(database, FakeSilver(database, copies_everything=True), [ORDERS, PAYMENTS]).check_reload()


def test_a_change_without_rows_fails():
    database = FakeDatabase(CUSTOMERS)
    database.changed_rows = 0
    with pytest.raises(ScenarioError, match="changed no row"):
        scenario(database, FakeSilver(database), [CUSTOMERS]).check_changes()


def test_a_deleted_row_that_silver_did_not_flag_fails(monkeypatch):
    database = FakeDatabase(CUSTOMERS)
    keys = iter([[{"id": 1, "version": 1}, {"id": 2, "version": 1}]])
    read = database.read

    def read_with_a_second_row_at_first(table):
        source = read(table)
        return SourceRows(source.key, source.columns, source.json_columns, next(keys, source.rows))

    monkeypatch.setattr(database, "read", read_with_a_second_row_at_first)
    with pytest.raises(ScenarioError, match="as deleted"):
        scenario(database, FakeSilver(database), [CUSTOMERS]).check_changes()


def test_the_signal_is_the_one_of_the_runbook():
    signal = reload_signal("sales.orders")
    assert signal.startswith("INSERT INTO public.debezium_signal")
    assert '"data-collections": ["sales.orders"], "type": "INCREMENTAL"' in signal
