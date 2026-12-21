"""Operator factory: the one place that turns a YAML task into an Airflow operator.

Airflow only orchestrates. The operators built here *call* the compute that does the
work (a Kubernetes pod, a Docker container, another DAG); no builder runs data
processing inside the Airflow worker.

Every builder receives the task's keys from YAML, except ``task_id``, ``operator``,
``upstream`` and ``downstream``, which the factory reads itself. A builder converts the
keys that YAML cannot express directly (Kubernetes resources, volumes, secrets, Docker
mounts) and passes the rest straight to the operator, so a typo in YAML fails when the
DAG is parsed, not when it runs.

To add an operator type, write a builder and register it::

    @OperatorFactory.register("my_type")
    def _my_type(task_id, dag, **kwargs):
        from airflow.providers.x.operators.y import MyOperator
        return MyOperator(task_id=task_id, dag=dag, **kwargs)

Airflow imports stay inside the builders, so this module (and the YAML validation that
uses it) loads without Airflow, and a DAG only imports the providers it uses.
"""

from __future__ import annotations

import copy
import os
from typing import TYPE_CHECKING, Any, Callable, ClassVar

if TYPE_CHECKING:
    from airflow.models import BaseOperator

    from airflow import DAG

Builder = Callable[..., "BaseOperator"]

# Registry prepended to images named without one ("duckdb-bronze:1.0"), so pipelines are
# the same in every environment: empty locally (kind), the ECR/GHCR registry in the cloud.
IMAGE_REGISTRY_ENV = "DAG_FACTORY_IMAGE_REGISTRY"

# Security contexts every kubernetes_pod task gets unless it (or the DAG's default_args)
# sets its own: the pod passes Pod Security "restricted" (k8s/RUNTIME_CONTRACT.md) when
# the image runs as a numeric non-root USER, as every processor image does. Set
# `security_context: {}` / `container_security_context: {}` to opt out (root images).
DEFAULT_POD_SECURITY_CONTEXT: dict[str, Any] = {
    "runAsNonRoot": True,
    "seccompProfile": {"type": "RuntimeDefault"},
}
DEFAULT_CONTAINER_SECURITY_CONTEXT: dict[str, Any] = {
    "allowPrivilegeEscalation": False,
    "capabilities": {"drop": ["ALL"]},
}


class OperatorBuildError(ValueError):
    """An operator could not be built from its YAML definition."""


class OperatorFactory:
    _builders: ClassVar[dict[str, Builder]] = {}

    @classmethod
    def register(cls, name: str) -> Callable[[Builder], Builder]:
        def decorator(builder: Builder) -> Builder:
            if name in cls._builders:
                raise ValueError(f"operator type {name!r} is already registered")
            cls._builders[name] = builder
            return builder

        return decorator

    @classmethod
    def available(cls) -> list[str]:
        return sorted(cls._builders)

    @classmethod
    def create(cls, operator: str, task_id: str, dag: DAG, arguments: dict[str, Any]) -> BaseOperator:
        builder = cls._builders.get(operator)
        if builder is None:
            raise OperatorBuildError(
                f"task {task_id!r}: unknown operator {operator!r}; available: {', '.join(cls.available())}"
            )
        try:
            return builder(task_id=task_id, dag=dag, **dict(arguments))
        except OperatorBuildError:
            raise
        except Exception as exc:  # the operator's own message says which argument is wrong
            raise OperatorBuildError(f"task {task_id!r} ({operator}): {exc}") from exc


def qualify_image(image: Any) -> Any:
    """Prefix ``image`` with $DAG_FACTORY_IMAGE_REGISTRY unless it already names a registry."""
    registry = os.environ.get(IMAGE_REGISTRY_ENV, "").strip().rstrip("/")
    if not registry or not isinstance(image, str) or "/" in image:
        return image
    return f"{registry}/{image}"


def _require(item: dict[str, Any], key: str, where: str) -> Any:
    if not isinstance(item, dict) or key not in item:
        raise OperatorBuildError(f"{where} needs '{key}'")
    return item[key]


# ---------------------------------------------------------------------- orchestration


@OperatorFactory.register("empty")
def _empty(task_id: str, dag: DAG, **kwargs: Any) -> BaseOperator:
    """A no-op task, for joining or fanning out branches."""
    from airflow.operators.empty import EmptyOperator

    return EmptyOperator(task_id=task_id, dag=dag, **kwargs)


@OperatorFactory.register("trigger_dag")
def _trigger_dag(task_id: str, dag: DAG, **kwargs: Any) -> BaseOperator:
    """Start another DAG, typically the next step in another domain.

    YAML: ``trigger_dag_id`` (required), ``conf``, ``wait_for_completion``, ...
    """
    from airflow.operators.trigger_dagrun import TriggerDagRunOperator

    return TriggerDagRunOperator(task_id=task_id, dag=dag, **kwargs)


@OperatorFactory.register("bash")
def _bash(task_id: str, dag: DAG, **kwargs: Any) -> BaseOperator:
    """A shell command on the Airflow worker.

    For light orchestration only, such as calling the CLI or API of a compute service.
    Data processing belongs in ``kubernetes_pod`` or ``docker``.
    YAML: ``bash_command`` (required), ``env``, ``append_env``, ``cwd``.
    """
    from airflow.operators.bash import BashOperator

    return BashOperator(task_id=task_id, dag=dag, **kwargs)


# ---------------------------------------------------------------------------- compute


@OperatorFactory.register("kubernetes_pod")
def _kubernetes_pod(
    task_id: str,
    dag: DAG,
    resources: dict[str, Any] | None = None,
    volumes: list[dict[str, Any]] | None = None,
    secrets: list[dict[str, Any]] | None = None,
    env_from: list[dict[str, Any]] | None = None,
    **kwargs: Any,
) -> BaseOperator:
    """Run a container image as a pod in Kubernetes.

    Which cluster to use (in-cluster or a kubeconfig, and the namespace) comes from the
    ``kubernetes_default`` connection, so pipelines stay the same in every environment.

    YAML, besides any KubernetesPodOperator argument (image, cmds, arguments, env_vars,
    image_pull_policy, labels, ...)::

        resources:                  # -> container_resources
          requests: {cpu: 250m, memory: 256Mi}
          limits: {cpu: 500m, memory: 512Mi}
        volumes:                    # -> volumes + volume_mounts
          - name: data
            mount_path: /app/data
            host_path: /tmp/airflow-data      # or: pvc: <claim name>, config_map: <name>
            host_path_type: DirectoryOrCreate # optional
            read_only: false                  # optional
        secrets:                    # Kubernetes secrets -> Secret objects
          - {secret: kaggle, key: username, env: KAGGLE_USERNAME}  # one key as an env var
          - {secret: kaggle}                                       # every key as env vars
          - {secret: certs, mount_path: /etc/certs}                # mounted as files
        env_from:                   # every key of a ConfigMap or Secret as env vars
          - {config_map: lake-config}
          - {secret: lake-s3-credentials, optional: true}          # absent in some envs
        security_context: {...}     # pod securityContext (camelCase keys), default
                                    # DEFAULT_POD_SECURITY_CONTEXT; {} = none
        container_security_context: {...}  # default DEFAULT_CONTAINER_SECURITY_CONTEXT

    An image without a registry ("duckdb-bronze:1.0") gets $DAG_FACTORY_IMAGE_REGISTRY.
    """
    from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator
    from airflow.providers.cncf.kubernetes.secret import Secret
    from kubernetes.client import models as k8s

    kwargs.setdefault("name", task_id.replace("_", "-"))
    if "image" in kwargs:
        kwargs["image"] = qualify_image(kwargs["image"])

    if resources is not None:
        kwargs["container_resources"] = k8s.V1ResourceRequirements(
            requests=resources.get("requests"), limits=resources.get("limits")
        )

    if volumes:
        kwargs["volumes"] = list(kwargs.get("volumes") or [])
        kwargs["volume_mounts"] = list(kwargs.get("volume_mounts") or [])
        for index, item in enumerate(volumes):
            where = f"volumes[{index}]"
            name = _require(item, "name", where)
            if "host_path" in item:
                source = {
                    "host_path": k8s.V1HostPathVolumeSource(
                        path=item["host_path"], type=item.get("host_path_type", "DirectoryOrCreate")
                    )
                }
            elif "pvc" in item:
                source = {
                    "persistent_volume_claim": k8s.V1PersistentVolumeClaimVolumeSource(
                        claim_name=item["pvc"], read_only=item.get("read_only", False)
                    )
                }
            elif "config_map" in item:
                source = {
                    "config_map": k8s.V1ConfigMapVolumeSource(
                        name=item["config_map"], optional=item.get("optional")
                    )
                }
            else:
                raise OperatorBuildError(f"{where} needs 'host_path', 'pvc' or 'config_map'")
            kwargs["volumes"].append(k8s.V1Volume(name=name, **source))
            kwargs["volume_mounts"].append(
                k8s.V1VolumeMount(
                    name=name,
                    mount_path=_require(item, "mount_path", where),
                    sub_path=item.get("sub_path"),
                    read_only=item.get("read_only", "config_map" in item),
                )
            )

    if secrets:
        built = []
        for index, item in enumerate(secrets):
            where = f"secrets[{index}]"
            secret_name = _require(item, "secret", where)
            if "mount_path" in item:
                built.append(Secret("volume", item["mount_path"], secret_name))
            elif "key" in item:
                built.append(Secret("env", _require(item, "env", where), secret_name, item["key"]))
            else:
                built.append(Secret("env", None, secret_name))
        kwargs["secrets"] = built

    if env_from:
        sources = []
        for index, item in enumerate(env_from):
            where = f"env_from[{index}]"
            optional = item.get("optional", False) if isinstance(item, dict) else False
            if isinstance(item, dict) and "config_map" in item:
                ref = {"config_map_ref": k8s.V1ConfigMapEnvSource(name=item["config_map"], optional=optional)}
            elif isinstance(item, dict) and "secret" in item:
                ref = {"secret_ref": k8s.V1SecretEnvSource(name=item["secret"], optional=optional)}
            else:
                raise OperatorBuildError(f"{where} needs 'config_map' or 'secret'")
            sources.append(k8s.V1EnvFromSource(prefix=item.get("prefix"), **ref))
        kwargs["env_from"] = sources

    dag_defaults = getattr(dag, "default_args", None) or {}
    for key, default in (
        ("security_context", DEFAULT_POD_SECURITY_CONTEXT),
        ("container_security_context", DEFAULT_CONTAINER_SECURITY_CONTEXT),
    ):
        if key not in kwargs and key not in dag_defaults:
            kwargs[key] = copy.deepcopy(default)
        elif key in kwargs and not kwargs[key]:
            kwargs[key] = None if key == "container_security_context" else {}

    return KubernetesPodOperator(task_id=task_id, dag=dag, **kwargs)


@OperatorFactory.register("docker")
def _docker(
    task_id: str, dag: DAG, mounts: list[dict[str, Any]] | None = None, **kwargs: Any
) -> BaseOperator:
    """Run a container on a Docker daemon.

    The workers need to reach the daemon (``docker_url``, by default the local socket).
    YAML, besides any DockerOperator argument (image, command, environment, ...)::

        mounts:
          - {source: /host/data, target: /app/data, type: bind, read_only: false}

    An image without a registry gets $DAG_FACTORY_IMAGE_REGISTRY, as for kubernetes_pod.
    """
    from airflow.providers.docker.operators.docker import DockerOperator
    from docker.types import Mount

    if "image" in kwargs:
        kwargs["image"] = qualify_image(kwargs["image"])
    if mounts:
        kwargs["mounts"] = [
            Mount(
                target=_require(item, "target", f"mounts[{index}]"),
                source=_require(item, "source", f"mounts[{index}]"),
                type=item.get("type", "bind"),
                read_only=item.get("read_only", False),
            )
            for index, item in enumerate(mounts)
        ]
    return DockerOperator(task_id=task_id, dag=dag, **kwargs)
