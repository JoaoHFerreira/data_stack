"""demo.sh and the two cluster tests, run for real with stand-ins for Docker, kind, Helm and kubectl.

The stand-ins (stubs/) keep a little state in files, so a second command sees what the first one did.
"""

import os
import re
import shutil
import signal
import socket
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
STUBS = Path(__file__).parent / "stubs"
# What demo.sh uses until it has checked the tools it needs.
BASIC_TOOLS = ("bash", "cat", "curl", "dirname", "env", "mktemp", "python3", "sha256sum")


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as server:
        return server.getsockname()[1]


class Machine:
    """A copy of the scripts, a PATH that starts with the stand-ins, and their state."""

    def __init__(self, folder):
        self.folder = folder
        self.repository = folder / "repository"
        self.state = folder / "state"
        self.home = self.repository / ".demo"
        self.stubs = self.repository / "k8s/.bin"
        for part in ("e2e/scripts", "e2e/demo", "e2e/cdc/scripts", "k8s/kind"):
            shutil.copytree(ROOT / part, self.repository / part)
        shutil.copytree(STUBS, self.stubs)
        for script in ("install-tools.sh", "deps.sh"):
            self._executable(self.repository / "k8s/scripts" / script, f'echo {script} >>"$STATE/calls"')
        self.state.mkdir()
        for name in ("images", "clusters", "runs", "calls"):
            (self.state / name).touch()
        temporary = folder / "tmp"
        temporary.mkdir()
        # On GitHub Actions the scripts build and clean up images in another way.
        inherited = {name: value for name, value in os.environ.items() if "ACTIONS" not in name}
        self.environment = inherited | {
            "PATH": f"{self.stubs}:{os.environ['PATH']}",
            "TMPDIR": str(temporary),
            "STATE": str(self.state),
            "REPOSITORY": str(self.repository),
            "DEMO_SKIP_CHECKS": "1",
            "POLL_SECONDS": "0",
            "TRY_EVERY": "0.1",
            "PORTAL_PORT": str(free_port()),
            "REQUESTS_PORT": str(free_port()),
            "CDC_COMMERCE_PORT": str(free_port()),
            "CDC_OPERATIONS_PORT": str(free_port()),
            "CDC_LAKE_PORT": str(free_port()),
            # What the demo must never use.
            "KUBECONFIG": "/the/cluster/of/the/user",
        }

    @staticmethod
    def _executable(path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/usr/bin/env bash\n{body}\n")
        path.chmod(0o755)

    def run(self, script, *arguments, **environment):
        """The finished process; `calls` then holds only what this command called."""
        (self.state / "calls").write_text("")
        return subprocess.run(
            [str(self.repository / script), *arguments],
            env=self.environment | environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def demo(self, *arguments, **environment):
        return self.run("e2e/demo/demo.sh", *arguments, **environment)

    def put(self, name, text=""):
        (self.state / name).write_text(text)

    def lines(self, name):
        return (self.state / name).read_text().splitlines()

    def calls(self, start):
        return [call for call in self.lines("calls") if call.startswith(start)]


@pytest.fixture
def machine(tmp_path):
    return Machine(tmp_path)


def installed(machine):
    return [call.split()[3] for call in machine.calls("helm upgrade --install")]


# ------------------------------------------------------------------ start
def test_start_creates_everything_and_runs_the_pipeline_once(machine):
    result = machine.demo("start")
    assert result.returncode == 0, result.stderr
    assert machine.lines("clusters") == ["data-stack-demo"]
    assert installed(machine) == ["runtime", "minio", "oltp", "airflow"]
    assert machine.lines("runs") == ["scheduled__1 success"]
    assert "uv ran show-gold" in result.stdout and "make demo-down" in result.stdout
    assert "demo-change-order" not in result.stdout


def test_only_the_kubeconfig_of_the_demo_is_used(machine):
    assert machine.demo("start", "full").returncode == 0
    used = [call for call in machine.lines("calls") if call.startswith(("kubectl", "helm", "kind"))]
    others = [call for call in used if f"[{machine.home}/kubeconfig]" not in call]
    assert used and others == []


def test_starting_again_changes_nothing(machine):
    machine.demo("start")
    result = machine.demo("start")
    assert result.returncode == 0 and "has run already" in result.stderr
    assert machine.calls("make") + machine.calls("kind create") + installed(machine) == []
    assert len(machine.lines("runs")) == 1


def test_full_adds_cdc_and_observability_to_a_light_demo(machine):
    machine.demo("start")
    result = machine.demo("start", "full")
    assert result.returncode == 0, result.stderr
    assert installed(machine) == ["kafka", "cdc-applier", "observability"]
    assert machine.calls("make") == [
        f"make --no-print-directory -C {machine.repository}/cdc {target} IMAGE_TAG=dev DOCKER_BUILD_ARGS="
        for target in ("image-strimzi", "image-applier")
    ]
    assert "--set pipelines.enabled=true" in " ".join(machine.calls("helm upgrade --install observability"))
    assert "demo-change-order" in result.stdout


@pytest.mark.parametrize(("cpus", "one_task"), [("4", True), ("8", False)])
def test_full_on_few_cpus_runs_one_task_at_a_time(machine, cpus, one_task):
    machine.put("cpus", cpus)
    assert machine.demo("start", "full").returncode == 0
    airflow = machine.calls("helm upgrade --install airflow")[0]
    assert ("MAX_ACTIVE_TASKS_PER_DAG=1" in airflow) == one_task


def test_a_failure_in_the_middle_is_continued_by_the_next_start(machine):
    machine.put("fail-airflow")
    failed = machine.demo("start")
    assert failed.returncode != 0
    assert "run the same command again" in failed.stderr and "The demo runs" not in failed.stdout

    (machine.state / "fail-airflow").unlink()
    result = machine.demo("start")
    assert result.returncode == 0, result.stderr
    assert machine.calls("make") == machine.calls("kind create") == []
    assert installed(machine) == ["airflow"]


def test_a_killed_install_is_removed_and_done_again(machine):
    machine.demo("start")
    machine.put("release-airflow", "pending-install")
    assert machine.demo("start").returncode == 0
    assert machine.calls("helm uninstall airflow")
    assert installed(machine) == ["airflow"]


def test_an_interrupted_cluster_is_created_again(machine):
    machine.put("fail-kind")
    assert machine.demo("start").returncode != 0
    (machine.state / "fail-kind").unlink()
    result = machine.demo("start")
    assert result.returncode == 0, result.stderr
    assert machine.calls("kind delete") and machine.lines("clusters") == ["data-stack-demo"]


def test_a_cluster_of_somebody_else_is_not_touched(machine):
    machine.put("clusters", "data-stack-demo\n")
    result = machine.demo("start")
    assert result.returncode != 0 and "did not create" in result.stderr
    assert machine.demo("down").returncode == 0
    assert machine.lines("clusters") == ["data-stack-demo"]
    assert machine.demo("start", DEMO_CLUSTER="other").returncode == 0
    assert machine.lines("clusters") == ["data-stack-demo", "other"]


@pytest.mark.parametrize("tool", ["docker", "uv", "make"])
def test_a_missing_tool_is_named_before_anything_is_created(machine, tool):
    (machine.stubs / tool).unlink()
    basic = machine.folder / "basic"
    basic.mkdir()
    for name in BASIC_TOOLS:
        (basic / name).symlink_to(shutil.which(name))
    result = machine.demo("start", PATH=str(basic))
    assert result.returncode != 0 and f"not installed: {tool}" in result.stderr
    assert machine.calls("kind") == [] and not machine.home.exists()


def test_a_stopped_docker_is_named(machine):
    machine.put("docker-stopped")
    result = machine.demo("start")
    assert result.returncode != 0 and "Docker does not answer" in result.stderr


def test_too_little_memory_stops_the_start(machine):
    machine.put("memory", str(4 * 1024**3))
    result = machine.demo("start", DEMO_SKIP_CHECKS="0")
    assert result.returncode != 0 and "not enough free memory" in result.stderr
    assert machine.calls("kind") == []


# ------------------------------------------------------------------ steps
def test_a_second_run_is_started_by_hand(machine):
    machine.demo("start")
    result = machine.demo("run")
    assert result.returncode == 0, result.stderr
    assert machine.lines("runs")[1].startswith("by_hand__")


def test_a_run_in_progress_is_followed(machine):
    machine.demo("start")
    machine.put("runs", "scheduled__1 success\nscheduled__2 running\n")
    result = machine.demo("run", DAG_TIMEOUT="1")
    assert "following run scheduled__2" in result.stderr and "did not finish" in result.stderr
    assert machine.calls("kubectl -n airflow exec deploy") == []


def test_a_failed_run_fails_the_step(machine):
    machine.demo("start")
    machine.put("outcome", "failed")
    assert machine.demo("run").returncode != 0


@pytest.mark.parametrize(("allowed", "status"), [("1", 0), ("0", 1)])
def test_a_retried_task_fails_only_the_test(machine, allowed, status):
    machine.demo("start")
    machine.put("retried-task", "silver_orders")
    assert machine.demo("run", ALLOW_RETRIES=allowed).returncode == status


@pytest.mark.parametrize("step", ["source", "gold", "quarantine", "quality", "break-row"])
def test_each_step_says_what_to_look_at(machine, step):
    machine.demo("start")
    result = machine.demo(step)
    assert result.returncode == 0, result.stderr
    assert "Look at:" in result.stdout


def test_the_change_is_followed_by_its_key_and_value(machine):
    machine.demo("start")
    assert "make demo-full" in machine.demo("change-order").stderr
    machine.demo("start", "full")
    result = machine.demo("change-order")
    assert result.returncode == 0, result.stderr
    assert "--table sales.orders --key order_id=7 --column coupon_code" in machine.calls("uv")[-1]


def test_a_step_without_a_demo_says_how_to_start_one(machine):
    result = machine.demo("gold")
    assert result.returncode != 0 and "make demo" in result.stderr


def test_a_used_port_is_named(machine):
    machine.demo("start")
    with socket.create_server(("127.0.0.1", 0)) as server:
        result = machine.demo("ui", DEMO_AIRFLOW_PORT=str(server.getsockname()[1]))
    assert result.returncode != 0 and "DEMO_AIRFLOW_PORT" in result.stderr


def test_the_web_pages_stay_open_until_ctrl_c(machine):
    machine.demo("start", "full")
    ports = {"DEMO_AIRFLOW_PORT": str(free_port()), "DEMO_GRAFANA_PORT": str(free_port())}
    # A session of its own, like a terminal: Ctrl-C goes to every process in it.
    with subprocess.Popen(
        [str(machine.repository / "e2e/demo/demo.sh"), "ui"],
        env=machine.environment | ports,
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as pages:
        text = "".join(iter(pages.stdout.readline, "Ctrl-C closes them.\n"))
        assert f"http://localhost:{ports['DEMO_AIRFLOW_PORT']}/dags/commerce__lake_daily" in text
        assert (
            f"http://localhost:{ports['DEMO_GRAFANA_PORT']}/dashboards  user admin, password secret" in text
        )
        os.killpg(pages.pid, signal.SIGINT)
        pages.wait(timeout=10)
    for port in ports.values():
        socket.create_server(("127.0.0.1", int(port))).close()  # fails while a page is still open


def test_an_unknown_command_prints_the_help(machine):
    result = machine.demo("dance")
    assert result.returncode == 2 and "demo.sh start [full]" in result.stderr


# ------------------------------------------------------------------ down
def test_down_removes_what_start_made_and_nothing_else(machine):
    machine.put("images", "postgres:16\nspark-bronze:dev\n")
    machine.put("clusters", "work\n")
    machine.demo("start")
    result = machine.demo("down")
    assert result.returncode == 0, result.stderr
    assert machine.lines("clusters") == ["work"]
    # spark-bronze:dev was here before; duckdb-gold:dev, oltp-simulator:dev and the node were not.
    assert sorted(set(machine.lines("images"))) == ["postgres:16", "spark-bronze:dev"]
    assert not machine.home.exists()


def test_down_without_a_demo_does_nothing(machine):
    result = machine.demo("down")
    assert result.returncode == 0 and "no demo to remove" in result.stderr
    assert machine.calls("kind") == machine.calls("docker") == []


def test_down_keeps_files_it_did_not_write(machine, tmp_path):
    home = tmp_path / "mine"
    home.mkdir()
    (home / "notes.txt").touch()
    machine.demo("start", DEMO_HOME=str(home))
    assert machine.demo("down", DEMO_HOME=str(home)).returncode == 0
    assert os.listdir(home) == ["notes.txt"]


# ------------------------------------------------------------------ the cluster tests
@pytest.mark.parametrize("script", ["e2e/scripts/kind-e2e.sh", "e2e/cdc/scripts/kind-cdc-e2e.sh"])
def test_the_cluster_tests_go_through_every_step_and_clean_up(machine, script):
    result = machine.run(script)
    assert result.returncode == 0, result.stderr
    assert "E2E OK" in result.stderr
    assert machine.lines("clusters") == []


def test_the_cdc_test_forwards_to_the_ports_it_is_given_and_not_to_the_defaults(machine):
    # A program that holds a default port (25432, 23306, 29000) must not make this test fail.
    result = machine.run("e2e/cdc/scripts/kind-cdc-e2e.sh")
    assert result.returncode == 0, result.stderr
    forwarded = set()
    for call in machine.calls("kubectl"):
        if match := re.search(r"port-forward service/\S+ (\d+):\d+ ", call):
            forwarded.add(int(match.group(1)))
    given = {
        int(machine.environment[name])
        for name in ("CDC_COMMERCE_PORT", "CDC_OPERATIONS_PORT", "CDC_LAKE_PORT")
    }
    assert forwarded == given


def test_the_batch_test_checks_the_lake_before_and_after_the_broken_row(machine):
    machine.run("e2e/scripts/kind-e2e.sh")
    checks = [call.split()[-1] for call in machine.calls("uv") if "images" not in call]
    assert checks.count("check-lake") == 2
    # The numbers after the broken row, asked in SQL, through the dashboard and through the data portal.
    assert checks[-5:] == ["check-trino", "check-metabase", "metabase-key", "portal-server", "check-portal"]
    assert [line.split("__")[0] for line in machine.lines("runs")] == ["scheduled", "by_hand"]


@pytest.mark.parametrize(
    ("registered", "problem"),
    [
        ('{"unreadable": {"gold_commerce.daily_sales": "type"}}', "cannot read a file"),
        (
            '{"tables": {"gold_commerce.daily_sales": "replaced"}, "unreadable": {}}',
            "registering twice changed the tables",
        ),
    ],
)
def test_the_batch_test_fails_when_the_tables_are_not_right_in_trino(machine, registered, problem):
    machine.put("registered", registered)
    result = machine.run("e2e/scripts/kind-e2e.sh")
    assert result.returncode != 0 and problem in result.stderr
    assert "----- log of trino" in result.stderr
    assert machine.lines("clusters") == []


@pytest.mark.parametrize(
    ("published", "problem"),
    [
        (
            '{"actions": {"Orders": "updated"}, "failing": {"Orders": "x"}}',
            "a card of the dashboard gives an error",
        ),
        ('{"actions": {"Orders": "created"}, "failing": {}}', "publishing twice made or removed something"),
    ],
)
def test_the_batch_test_fails_when_the_dashboard_is_not_right(machine, published, problem):
    machine.put("published", published)
    result = machine.run("e2e/scripts/kind-e2e.sh")
    assert result.returncode != 0 and problem in result.stderr
    assert "----- log of metabase" in result.stderr
    assert machine.lines("clusters") == []


def test_the_portal_gets_its_own_keys_and_never_the_one_of_the_pipeline(machine):
    machine.run("e2e/scripts/kind-e2e.sh")
    (settings,) = machine.lines("portal-settings")
    # Every secret of the stand-in for the cluster is the word "secret".
    assert "PORTAL_LAKE_ACCESS_KEY=secret" in settings and "PORTAL_AIRFLOW_PASSWORD=secret" in settings
    assert "PORTAL_SOURCES=postgres://secret@127.0.0.1:15432/commerce,mysql://" in settings
    assert "PORTAL_METABASE_API_KEY=uv ran metabase-key" in settings
    assert "AWS_ACCESS_KEY_ID" not in settings and "AWS_SECRET_ACCESS_KEY" not in settings


def test_requests_are_merged_into_a_copy_that_the_cluster_mounts(machine):
    result = machine.run("e2e/scripts/kind-e2e.sh")
    assert result.returncode == 0, result.stderr
    assert machine.lines("merged") == ["./addresses.yaml", "./gold.yaml", "./suppliers.yaml"]
    (mounted,) = [line.split()[2] for line in machine.lines("kind-config") if "- hostPath:" in line]
    assert mounted.startswith(machine.environment["TMPDIR"]) and mounted.endswith("/repository")
    assert not list(machine.repository.glob("*.yaml")), "the repository of the user changed"
    (settings,) = machine.lines("requests-settings")
    assert "PORTAL_GIT=yes" in settings and f"PORTAL_REPOSITORY={mounted}" in settings
    assert "AWS_ACCESS_KEY_ID" not in settings and "PORTAL_TRINO_URL" not in settings
    # The server that shows the platform makes no branches.
    assert "PORTAL_GIT" not in machine.lines("portal-settings")[0]


def test_the_waiting_pipeline_is_switched_on_first_and_runs_once(machine):
    machine.run("e2e/scripts/kind-e2e.sh")
    switched_on = [
        call.split("dags unpause ")[1].split()[0] for call in machine.calls("kubectl") if "unpause" in call
    ]
    names = ("lake_daily", "gold_purchases_per_country", "addresses", "purchase_orders", "suppliers")
    assert switched_on == [f"commerce__{name}" for name in names]
    assert machine.lines("runs-commerce__gold_purchases_per_country") == ["dataset_triggered__1 success"]


def test_a_gold_pipeline_that_does_not_wait_fails_the_test(machine):
    machine.put("starts-gold", "commerce__addresses")
    result = machine.run("e2e/scripts/kind-e2e.sh")
    assert result.returncode != 0
    assert "gold_purchases_per_country started before purchase_orders was there" in result.stderr


def test_wrong_tables_fail_the_test_and_show_the_log_of_the_portal(machine):
    machine.put("fail-check-requests")
    result = machine.run("e2e/scripts/kind-e2e.sh")
    assert result.returncode != 0 and "the tables are not what was asked for" in result.stderr
    assert "----- log of the portal (requests)\nuv ran portal-server" in result.stderr
    assert machine.lines("clusters") == []


def test_a_wrong_portal_fails_the_test_and_shows_its_log(machine):
    machine.put("fail-check-portal")
    result = machine.run("e2e/scripts/kind-e2e.sh")
    assert result.returncode != 0 and "the data portal is not right" in result.stderr
    assert "----- log of the portal (portal)\nuv ran portal-server" in result.stderr
    assert machine.lines("clusters") == []


def test_a_failed_install_prints_the_diagnosis_and_deletes_the_cluster(machine):
    machine.put("fail-airflow")
    result = machine.run("e2e/scripts/kind-e2e.sh")
    assert result.returncode != 0
    assert "----- scheduler log" in result.stderr
    assert machine.lines("clusters") == []
