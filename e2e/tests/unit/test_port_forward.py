"""`forward` and `forward_to_free_port` of scripts/kind-lib.sh, against a kubectl that hangs or fails."""

import os
import socket
import subprocess
from pathlib import Path

import pytest

LIBRARY = Path(__file__).parents[2] / "scripts" / "kind-lib.sh"

# The first $BAD_TRIES port-forwards say something and then never listen, as kubectl did in CI.
KUBECTL = """#!/usr/bin/env bash
case "$*" in
  *endpointslices*) echo 10.244.0.7; exit ;;
esac
echo "$$" >>"$STATE/tries"
if (($(wc -l <"$STATE/tries") <= BAD_TRIES)); then
  echo "GET https://cluster/pods/x" >&2
  if [[ "$BAD_WAY" == ends ]]; then echo "error: lost connection to pod" >&2; exit 1; fi
  exec sleep 60
fi
ports="${*: -1}"
exec python3 -c '
import socket, sys, time
server = socket.create_server(("127.0.0.1", int(sys.argv[1] or 0)))
print(f"Forwarding from 127.0.0.1:{server.getsockname()[1]} -> 90", flush=True)
time.sleep(60)' "${ports%%:*}"
"""


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as server:
        return server.getsockname()[1]


@pytest.fixture
def run(tmp_path):
    kubectl = tmp_path / "bin" / "kubectl"
    kubectl.parent.mkdir()
    kubectl.write_text(KUBECTL)
    kubectl.chmod(0o755)

    def run(command, bad_tries, bad_way="hangs"):
        # The library puts k8s/.bin first in the PATH: the stub has to come before it.
        script = f"""set -euo pipefail
LOG_NAME=test
source {LIBRARY}
trap 'kill $(jobs -p) 2>/dev/null || true; rm -rf "$WORKDIR"' EXIT
PATH="{kubectl.parent}:$PATH"
FORWARD_TIMEOUT=2
{command}
echo "running: $(jobs -pr | wc -l)"
"""
        env = {**os.environ, "STATE": str(tmp_path), "BAD_TRIES": str(bad_tries), "BAD_WAY": bad_way}
        bash = ["bash", "-c", script]
        return subprocess.run(bash, check=False, env=env, capture_output=True, text=True, timeout=50)

    return run


def commands():
    port = free_port()
    return {
        "a port": f"forward lake minio {port} 90; port_is_open {port}",
        "a free port": 'forward_to_free_port lake minio 90; port_is_open "$LOCAL_PORT"',
    }


@pytest.mark.parametrize("kind", ["a port", "a free port"])
def test_a_connection_that_opens_says_nothing(run, kind):
    done = run(commands()[kind], bad_tries=0)
    assert (done.returncode, done.stdout, done.stderr) == (0, "running: 1\n", "")


@pytest.mark.parametrize("kind", ["a port", "a free port"])
@pytest.mark.parametrize("bad_way", ["hangs", "ends"])
def test_a_connection_that_does_not_open_is_made_again_and_reported(run, kind, bad_way):
    done = run(commands()[kind], bad_tries=1, bad_way=bad_way)
    assert (done.returncode, done.stdout) == (0, "running: 1\n"), done.stderr
    assert "port-forward to minio did not open (try 1 of 3)" in done.stderr
    assert "GET https://cluster/pods/x" in done.stderr
    assert ("lost connection to pod" in done.stderr) == (bad_way == "ends")


def test_it_gives_up_when_none_opens(run):
    done = run(commands()["a port"], bad_tries=9)
    assert done.returncode == 1 and "running" not in done.stdout
    assert "try 3 of 3" in done.stderr and "FAILED: no port-forward to minio" in done.stderr
