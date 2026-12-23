"""Policy test: k8s/kind/cluster.yaml and terraform/modules/local_cluster describe one kind cluster.

The scripts and the e2e tests create the cluster from the first file, `terraform apply` of envs/local from
the second. The module's own test uses a mocked provider and does not read the YAML file. The Terraform files
are read as text, so no Terraform is needed; a block written in another way fails, and then this test changes.
"""

import re
import tomllib

import pytest
import yaml
from changed_components import ChangeDetector
from conftest import ROOT
from registry import load as load_registry

CLUSTER = ROOT / "k8s/kind/cluster.yaml"
MODULE = ROOT / "terraform/modules/local_cluster/main.tf"
MODULE_VARIABLES = ROOT / "terraform/modules/local_cluster/variables.tf"
ENV_VARIABLES = ROOT / "terraform/envs/local/variables.tf"
ENV_MAIN = ROOT / "terraform/envs/local/main.tf"
MOUNT = re.compile(r'container_path\s*=\s*"([^"]*)"\s*read_only\s*=\s*(true|false)')
HEREDOC = re.compile(r"<<-TOML\n(.*?)\n\s*TOML\n", re.S)


def cluster() -> dict:
    return yaml.safe_load(CLUSTER.read_text())


def default_of(file, variable) -> str:
    block = re.search(rf'^variable "{variable}" \{{\n(.*?)^\}}', file.read_text(), re.M | re.S)
    default = block and re.search(r'^\s*default\s*=\s*"([^"]*)"', block[1], re.M)
    assert default, f"{file.relative_to(ROOT)}: no text default for variable {variable!r}"
    return default[1]


def test_same_name():
    assert default_of(MODULE_VARIABLES, "name") == cluster()["name"]
    assert default_of(ENV_VARIABLES, "cluster_name") == cluster()["name"]


def test_same_node_image():
    images = {node.get("image") for node in cluster()["nodes"]}
    assert images == {default_of(MODULE_VARIABLES, "node_image")}


def test_terraform_uses_these_values():
    """A literal in the resource, or an image given by envs/local, would leave the defaults unused."""
    module = MODULE.read_text()
    assert re.search(r"^\s*name\s*=\s*var\.name$", module, re.M)
    assert re.search(r"^\s*node_image\s*=\s*var\.node_image$", module, re.M)
    assert re.search(r"^\s*name\s*=\s*var\.cluster_name$", ENV_MAIN.read_text(), re.M)
    assert not re.search(r"^\s*node_image\s*=", ENV_MAIN.read_text(), re.M)


def test_same_mounts():
    """The host path differs by design: the scripts replace REPO_ROOT, Terraform has `repo_root`."""
    wanted = [
        sorted((mount["containerPath"], mount.get("readOnly", False)) for mount in node["extraMounts"])
        for node in cluster()["nodes"]
    ]
    module = MODULE.read_text()
    found = [(path, read_only == "true") for path, read_only in MOUNT.findall(module)]
    assert found, "no extra_mounts in the module"
    assert len(found) == module.count('dynamic "extra_mounts"'), "a mount without container_path, read_only"
    # One block for the control plane and one for the workers, each the mount of the YAML file's nodes.
    assert all([mount] == node for mount in found for node in wanted), f"{found} differs from {wanted}"


def test_same_registry_folder():
    patches = HEREDOC.findall(MODULE.read_text())
    assert [tomllib.loads(patch) for patch in patches] == [
        tomllib.loads(patch) for patch in cluster()["containerdConfigPatches"]
    ]


@pytest.mark.parametrize(
    "changed",
    [CLUSTER, MODULE, MODULE_VARIABLES, ENV_VARIABLES, ENV_MAIN],
    ids=lambda path: path.relative_to(ROOT).as_posix(),
)
def test_a_change_to_one_file_alone_runs_this_test(changed):
    detector = ChangeDetector(load_registry(), ROOT)
    path = changed.relative_to(ROOT).as_posix()
    assert "ci" in detector.detect([path]).components
