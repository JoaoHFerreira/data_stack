"""The charts run the files of this folder, not copies that could go stale."""

import pytest

from lake import ANALYTICS, CHARTS


@pytest.mark.parametrize(
    ("in_the_chart", "in_git"),
    [
        ("trino/files/tables", "tables"),
        ("trino/files/register_tables.py", "jobs/register_tables.py"),
        ("pipeline-runtime/files/tables", "tables"),
        ("pipeline-runtime/files/check_columns.py", "jobs/check_columns.py"),
        ("metabase/files/dashboards", "dashboards"),
        ("metabase/files/metrics", "metrics"),
        ("metabase/files/publish_dashboards.py", "jobs/publish_dashboards.py"),
    ],
)
def test_the_chart_links_to_the_file(in_the_chart, in_git):
    link = CHARTS / in_the_chart
    assert link.is_symlink()
    assert link.resolve() == ANALYTICS / in_git
