import sys
import textwrap
from pathlib import Path

import pytest

DAGS_DIR = Path(__file__).resolve().parents[2] / "airflow" / "dags"
DOMAINS_DIR = DAGS_DIR / "domains"

# Airflow puts the dags folder on sys.path; do the same so `import dag_factory` works.
if str(DAGS_DIR) not in sys.path:
    sys.path.insert(0, str(DAGS_DIR))


@pytest.fixture
def domains(tmp_path):
    """Write YAML files under a temporary domains folder: domains("sales/orders.yaml", text)."""

    def write(relative_path, text):
        path = tmp_path / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))
        return path

    write.root = tmp_path
    return write
