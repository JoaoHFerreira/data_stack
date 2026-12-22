import pytest

from observability_e2e.alerts import ArrivalCheck, ExpectedAlert
from observability_e2e.waiting import CheckError

FAILED = ExpectedAlert("PipelineFailed", "dag_id", "maintenance")
DOWN = ExpectedAlert("CdcApplierDown", "applier", "sales")
TEXT = {"summary": "It failed.", "runbook_url": "https://example.com/RUNBOOK.md#x"}


class Reader:
    def __init__(self, *alerts):
        self._alerts = alerts

    def alerts(self):
        return list(self._alerts)


def alert(name, annotations=TEXT, **labels):
    return {"labels": {"alertname": name, **labels}, "annotations": annotations}


FAILED_ALERT = alert("PipelineFailed", dag_id="maintenance")
DOWN_ALERT = alert("CdcApplierDown", applier="sales")


def test_all_alerts_arrived_everywhere():
    readers = {"Alertmanager": Reader(FAILED_ALERT, DOWN_ALERT), "Grafana": Reader(DOWN_ALERT, FAILED_ALERT)}
    assert ArrivalCheck([FAILED, DOWN], readers).problem() is None


def test_an_alert_that_did_not_arrive():
    readers = {"Alertmanager": Reader(FAILED_ALERT, DOWN_ALERT), "Grafana": Reader(FAILED_ALERT)}
    problem = ArrivalCheck([FAILED, DOWN], readers).problem()
    assert problem == "CdcApplierDown:applier=sales is not in Grafana"


@pytest.mark.parametrize(
    "unexpected",
    [alert("CdcConnectorDown", server="pg"), alert("CdcApplierDown", applier="operations")],
    ids=["another alert", "the alert of another applier"],
)
def test_an_unexpected_alert_ends_the_test(unexpected):
    with pytest.raises(CheckError, match="nothing in this test explains"):
        ArrivalCheck([DOWN], {"Alertmanager": Reader(DOWN_ALERT, unexpected)}).problem()


@pytest.mark.parametrize(
    "annotations",
    [
        {**TEXT, "summary": "<error expanding template: nil>"},
        {"runbook_url": TEXT["runbook_url"]},
        {"summary": TEXT["summary"]},
    ],
)
def test_an_alert_that_a_person_cannot_use(annotations):
    broken = alert("CdcApplierDown", annotations, applier="sales")
    with pytest.raises(CheckError):
        ArrivalCheck([DOWN], {"Alertmanager": Reader(broken)}).problem()


def test_the_form_of_an_expected_alert():
    assert ExpectedAlert.parse("CdcApplierDown:applier=sales") == DOWN
    with pytest.raises(ValueError, match="NAME:LABEL=VALUE"):
        ExpectedAlert.parse("CdcApplierDown")
