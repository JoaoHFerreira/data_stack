"""ci/scripts/*.sh with fake docker/make executables (no Docker needed)."""

import json
import subprocess

import pytest
from conftest import SCRIPTS


def run(script, *args, env, stdin=None):
    return subprocess.run(
        [str(SCRIPTS / script), *args], env=env, input=stdin, capture_output=True, text=True, check=False
    )


# -------------------------------------------------------------------- test-services.sh
def test_env_defaults_and_ports(fake_bin):
    env = {**fake_bin.env, "TEST_MYSQL_PORT": "13306"}
    proc = run("test-services.sh", "env", "mysql,s3", env=env)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert "TEST_MYSQL_PORT=13306" in lines and "TEST_S3_ENDPOINT=http://127.0.0.1:5000" in lines
    assert "AWS_ACCESS_KEY_ID=test" in lines
    assert not any(line.startswith("TEST_PG_") for line in lines)


def test_env_default_is_all_and_github_env(fake_bin, tmp_path):
    gh = tmp_path / "gh_env"
    proc = run("test-services.sh", "env", "--github-env", env={**fake_bin.env, "GITHUB_ENV": str(gh)})
    assert proc.returncode == 0
    text = gh.read_text()
    assert "TEST_PG_USER=test" in text and "TEST_MYSQL_PASSWORD=test" in text and "TEST_S3_ENDPOINT" in text


def test_unknown_service_and_command(fake_bin):
    assert run("test-services.sh", "env", "redis", env=fake_bin.env).returncode == 2
    assert run("test-services.sh", "explode", env=fake_bin.env).returncode == 2


def test_up_runs_compose_and_verifies(fake_bin):
    # fake docker: `compose exec ... SHOW wal_level` -> logical; mysql modes -> ON ROW FULL 1
    fake_bin(
        "docker",
        r"""
case "$*" in
  *"SHOW wal_level"*) echo logical ;;
  *"@@gtid_mode"*) printf 'ON\tROW\tFULL\t1\n' ;;
esac
exit 0""",
    )
    proc = run("test-services.sh", "up", "postgres", "mysql", env=fake_bin.env)
    assert proc.returncode == 0, proc.stderr
    calls = fake_bin.log.read_text()
    assert "up --detach --wait --wait-timeout 300 postgres mysql" in calls
    assert "GRANT ALL PRIVILEGES ON *.* TO 'test'@'%'" in calls
    assert "TEST_PG_HOST=127.0.0.1" in proc.stdout


def test_up_fails_on_wrong_server_config(fake_bin):
    fake_bin("docker", 'case "$*" in *"SHOW wal_level"*) echo replica ;; esac; exit 0')
    proc = run("test-services.sh", "up", "postgres", env=fake_bin.env)
    assert proc.returncode == 2 and "expected 'logical'" in proc.stderr


def test_down(fake_bin):
    fake_bin("docker")
    assert run("test-services.sh", "down", env=fake_bin.env).returncode == 0
    assert "down --volumes --remove-orphans" in fake_bin.log.read_text()


# -------------------------------------------------------------------- build-images.sh
def build_fakes(fake_bin, built):
    fake_bin("make")
    listing = "\\n".join(f"ci.local/data-stack/{name}:build-1-1" for name in built)
    fake_bin("docker", f'[[ "$1 $2" == "image ls" ]] && printf "{listing}\\n"; exit 0')


def test_build_images_discovers_and_checks(fake_bin, tmp_path):
    build_fakes(fake_bin, ["cdc-applier", "cdc-connect"])
    out = tmp_path / "out"
    env = {
        **fake_bin.env,
        "GITHUB_RUN_ID": "1",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_OUTPUT": str(out),
        "DOCKER_BUILD_ARGS": "--load",
    }
    proc = run("build-images.sh", "cdc", "cdc-connect", "cdc-applier", env=env)
    assert proc.returncode == 0, proc.stderr
    assert (
        "make -C cdc image IMAGE_REGISTRY=ci.local/data-stack IMAGE_TAG=build-1-1 DOCKER_BUILD_ARGS=--load"
        in (fake_bin.log.read_text())
    )
    assert 'names=["cdc-applier", "cdc-connect"]' in out.read_text()
    assert "ci.local/data-stack/cdc-connect:build-1-1" in proc.stdout


def test_build_images_missing_and_undeclared(fake_bin):
    build_fakes(fake_bin, ["extra"])
    env = {**fake_bin.env, "GITHUB_RUN_ID": "1", "GITHUB_RUN_ATTEMPT": "1"}
    proc = run("build-images.sh", "x", "wanted", env=env)
    assert proc.returncode == 1
    assert "did not build wanted" in proc.stderr and "undeclared image" in proc.stderr


# -------------------------------------------------------------------- publish-images.sh
def test_publish_images(fake_bin, tmp_path):
    fake_bin(
        "docker",
        r"""
if [[ "$1 $2" == "image inspect" ]]; then
  ref="${@: -1}"; echo "${ref%:*}@sha256:abc"
fi
exit 0""",
    )
    refs = tmp_path / "refs"
    refs.write_text("ci.local/data-stack/duckdb-bronze:build-1-1\n")
    out = tmp_path / "out"
    env = {
        **fake_bin.env,
        "TARGET_REGISTRIES": "ghcr.io/o/data-stack",
        "TAGS": "abc123 main",
        "GITHUB_OUTPUT": str(out),
    }
    proc = run("publish-images.sh", str(refs), env=env)
    assert proc.returncode == 0, proc.stderr
    calls = fake_bin.log.read_text()
    assert "docker push --quiet ghcr.io/o/data-stack/duckdb-bronze:abc123" in calls
    assert "docker push --quiet ghcr.io/o/data-stack/duckdb-bronze:main" in calls
    subjects = json.loads(out.read_text().split("=", 1)[1])
    assert subjects == [
        {"image": "duckdb-bronze", "name": "ghcr.io/o/data-stack/duckdb-bronze", "digest": "sha256:abc"}
    ]


@pytest.mark.parametrize(("failed_pushes", "returncode", "pushes"), [(2, 0, 3), (99, 1, 4)])
def test_publish_retries_failed_pushes(fake_bin, tmp_path, failed_pushes, returncode, pushes):
    counter = tmp_path / "pushes"
    fake_bin(
        "docker",
        f"""
if [[ "$1" == push ]]; then
  echo x >> "{counter}"
  if (( $(wc -l < "{counter}") <= {failed_pushes} )); then echo "unknown blob" >&2; exit 1; fi
fi
if [[ "$1 $2" == "image inspect" ]]; then ref="${{@: -1}}"; echo "${{ref%:*}}@sha256:abc"; fi
exit 0""",
    )
    refs, out = tmp_path / "refs", tmp_path / "out"
    refs.write_text("ci.local/data-stack/oltp-simulator:build-1-1\n")
    env = {
        **fake_bin.env,
        "TARGET_REGISTRIES": "ghcr.io/o/data-stack",
        "TAGS": "abc123",
        "PUSH_RETRY_SECONDS": "0",
        "GITHUB_OUTPUT": str(out),
    }
    proc = run("publish-images.sh", str(refs), env=env)
    assert proc.returncode == returncode, proc.stderr
    assert len(counter.read_text().splitlines()) == pushes
    assert out.exists() == (returncode == 0), "a failed push must not report subjects to attest"


def test_publish_requires_config(fake_bin, tmp_path):
    (tmp_path / "r").write_text("")
    assert run("publish-images.sh", str(tmp_path / "r"), env=fake_bin.env).returncode == 2


# -------------------------------------------------------------------- last-published.sh
@pytest.mark.parametrize("published", ["an ancestor", "unknown commit", "none"])
def test_last_published(fake_bin, tmp_path, published):
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run([*git, "init", "-q"], cwd=repo, check=True)
    for message in ("published", "cancelled run", "head"):
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", message], cwd=repo, check=True)
    first = subprocess.run(
        ["git", "rev-parse", "HEAD~2"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    answer = {"an ancestor": first, "unknown commit": "f" * 40, "none": ""}[published]
    fake_bin("gh", f'echo "{answer}"')
    proc = subprocess.run(
        [str(SCRIPTS / "last-published.sh")],
        cwd=repo,
        env={**fake_bin.env, "GITHUB_REPOSITORY": "o/r"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (first if published == "an ancestor" else "")
    assert "event=push&status=success" in fake_bin.log.read_text()


# -------------------------------------------------------------------- promote-images.sh
def promote(fake_bin, images, *, existing=(), copy_status=0, **env):
    """Run promote-images.sh against registries that hold only the `existing` references."""
    cases = "|".join(existing) or "-"
    fake_bin(
        "docker",
        f"""
if [[ "$3" == inspect ]]; then
  case "$4" in {cases}) exit 0 ;; *) echo "ERROR: $4: not found" >&2; exit 1 ;; esac
fi
exit {copy_status}""",
    )
    fake_bin.log.touch()
    registries = {"SOURCE_REGISTRY": "ghcr.io/O/data-stack", "TARGET_REGISTRY": "ecr/x"}
    proc = run("promote-images.sh", env={**fake_bin.env, **registries, **env}, stdin="\n".join([*images, ""]))
    copies = [line for line in fake_bin.log.read_text().splitlines() if "create" in line]
    return proc, [line.split("--tag ")[1] for line in copies]


def test_promote_puts_every_image_under_the_deployed_tag(fake_bin):
    """One component changed (a), another keeps the image of an earlier commit (b), a rerun finds c."""
    existing = ["ghcr.io/o/data-stack/a:abc", "ghcr.io/o/data-stack/b:main", "ecr/x/c:abc"]
    proc, copies = promote(fake_bin, ["a", "b", "c"], existing=existing, IMAGE_TAG="abc")
    assert proc.returncode == 0, proc.stderr
    assert copies == ["ecr/x/a:abc ghcr.io/o/data-stack/a:abc", "ecr/x/b:abc ghcr.io/o/data-stack/b:main"]
    assert "ecr/x/c:abc already present" in proc.stdout


def test_promote_stops_when_an_image_was_never_published(fake_bin):
    existing = ["ghcr.io/o/data-stack/a:abc"]
    proc, copies = promote(fake_bin, ["a", "b", "c"], existing=existing, IMAGE_TAG="abc")
    assert proc.returncode == 1
    assert copies == []  # not even `a`: a deployment has every image or does not start
    for image in ("b", "c"):
        assert f"{image}: ghcr.io/o/data-stack has no tag abc main" in proc.stdout
    assert "2 image(s) missing, nothing copied or deployed" in proc.stderr


def test_a_rollback_never_takes_the_images_of_main(fake_bin):
    """deploy.yml passes the same tag twice: an image of another commit is no substitute."""
    existing = ["ecr/x/a:old", "ghcr.io/o/data-stack/b:main"]
    proc, copies = promote(fake_bin, ["a", "b"], existing=existing, IMAGE_TAG="old", SOURCE_TAG="old")
    assert (proc.returncode, copies) == (1, [])
    assert "b: ghcr.io/o/data-stack has no tag old (" in proc.stdout


def test_promote_explains_a_copy_that_fails(fake_bin):
    existing = ["ghcr.io/o/data-stack/a:abc"]
    proc, _ = promote(fake_bin, ["a"], existing=existing, copy_status=1, IMAGE_TAG="abc")
    assert proc.returncode == 1
    assert "if its ECR repository does not exist yet" in proc.stdout


@pytest.mark.parametrize(("images", "tag"), [([], "abc"), (["a"], "")])
def test_promote_needs_images_and_a_tag(fake_bin, images, tag):
    proc, copies = promote(fake_bin, images, IMAGE_TAG=tag)
    assert proc.returncode != 0
    assert copies == []


# -------------------------------------------------------------------- terraform-env.sh
def test_terraform_env_init_writes_backend(fake_bin, tmp_path):
    fake_bin("terraform")
    fake_bin("make")
    tf_dir = tmp_path / "env"
    tf_dir.mkdir()
    env = {
        **fake_bin.env,
        "TF_ENV": "dev",
        "TF_DIR": str(tf_dir),
        "TF_STATE_BUCKET": "b",
        "AWS_REGION": "eu-west-1",
    }
    proc = run("terraform-env.sh", "init", env=env)
    assert proc.returncode == 0, proc.stderr
    backend = (tf_dir / "backend.hcl").read_text()
    assert 'key          = "dev/terraform.tfstate"' in backend and 'region       = "eu-west-1"' in backend
    assert "kms_key_id" not in backend
    assert "make -C k8s deps" in fake_bin.log.read_text()
    assert run("terraform-env.sh", "init", env={**env, "TF_STATE_BUCKET": ""}).returncode != 0


def test_terraform_env_plan_passes_image_tag(fake_bin, tmp_path):
    fake_bin("terraform", 'echo "Plan: 1 to add, 0 to change, 0 to destroy."; exit 2')
    env = {**fake_bin.env, "TF_ENV": "dev", "TF_DIR": str(tmp_path), "IMAGE_TAG": "abc"}
    proc = subprocess.run(
        [str(SCRIPTS / "terraform-env.sh"), "plan"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr  # exit 2 (changes) is not a failure
    assert "-var image_tag=abc" in fake_bin.log.read_text()
    assert "Plan: 1 to add" in (tmp_path / "plan.txt").read_text()


# ------------------------------------------------------------------- apply-rulesets.sh
def test_apply_rulesets_dry_run_sends_no_write(fake_bin):
    fake_bin("gh", 'case "$*" in *\\"main\\"*) echo 42 ;; esac')
    proc = run("apply-rulesets.sh", "o/r", "--dry-run", env=fake_bin.env)
    assert proc.returncode == 0, proc.stderr
    assert "would update ruleset 42 'main'" in proc.stdout
    assert "would create ruleset 'release-tags'" in proc.stdout
    calls = fake_bin.log.read_text()
    assert "--method" not in calls and "--input" not in calls


def test_apply_rulesets_rejects_a_misspelled_dry_run(fake_bin):
    fake_bin("gh")
    proc = run("apply-rulesets.sh", "o/r", "--dryrun", env=fake_bin.env)
    assert proc.returncode == 2 and "usage" in proc.stderr
    assert not fake_bin.log.exists()


def test_apply_rulesets_stops_when_rulesets_cannot_be_listed(fake_bin):
    fake_bin("gh", "echo 'HTTP 401' >&2; exit 1")
    proc = run("apply-rulesets.sh", "o/r", env=fake_bin.env)
    assert proc.returncode != 0 and "HTTP 401" in proc.stderr
    assert "--method" not in fake_bin.log.read_text()
