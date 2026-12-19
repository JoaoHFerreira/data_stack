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

from typing import TYPE_CHECKING, Any, Callable, Dict, List

if TYPE_CHECKING:
    from airflow import DAG
    from airflow.models import BaseOperator

Builder = Callable[..., "BaseOperator"]


class OperatorBuildError(ValueError):
    """An operator could not be built from its YAML definition."""


class OperatorFactory:
    _builders: Dict[str, Builder] = {}

    @classmethod
    def register(cls, name: str) -> Callable[[Builder], Builder]:
        def decorator(builder: Builder) -> Builder:
            if name in cls._builders:
                raise ValueError(f"operator type {name!r} is already registered")
            cls._builders[name] = builder
            return builder

        return decorator

    @classmethod
    def available(cls) -> List[str]:
        return sorted(cls._builders)

    @classmethod
    def create(cls, operator: str, task_id: str, dag: "DAG", arguments: Dict[str, Any]) -> "BaseOperator":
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


def _require(item: Dict[str, Any], key: str, where: str) -> Any:
    if not isinstance(item, dict) or key not in item:
        raise OperatorBuildError(f"{where} needs '{key}'")
    return item[key]


# ---------------------------------------------------------------------- orchestration


@OperatorFactory.register("empty")
def _empty(task_id: str, dag: "DAG", **kwargs: Any) -> "BaseOperator":
    """A no-op task, for joining or fanning out branches."""
    from airflow.operators.empty import EmptyOperator

    return EmptyOperator(task_id=task_id, dag=dag, **kwargs)


@OperatorFactory.register("trigger_dag")
def _trigger_dag(task_id: str, dag: "DAG", **kwargs: Any) -> "BaseOperator":
    """Start another DAG, typically the next step in another domain.

    YAML: ``trigger_dag_id`` (required), ``conf``, ``wait_for_completion``, ...
    """
    from airflow.operators.trigger_dagrun import TriggerDagRunOperator

    return TriggerDagRunOperator(task_id=task_id, dag=dag, **kwargs)


@OperatorFactory.register("bash")
def _bash(task_id: str, dag: "DAG", **kwargs: Any) -> "BaseOperator":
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
    dag: "DAG",
    resources: Dict[str, Any] = None,
    volumes: List[Dict[str, Any]] = None,
    secrets: List[Dict[str, Any]] = None,
    **kwargs: Any,
) -> "BaseOperator":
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
            host_path: /tmp/airflow-data      # or: pvc: <claim name>
            host_path_type: DirectoryOrCreate # optional
            read_only: false                  # optional
        secrets:                    # Kubernetes secrets -> Secret objects
          - {secret: kaggle, key: username, env: KAGGLE_USERNAME}  # one key as an env var
          - {secret: kaggle}                                       # every key as env vars
          - {secret: certs, mount_path: /etc/certs}                # mounted as files
    """
    from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator
    from airflow.providers.cncf.kubernetes.secret import Secret
    from kubernetes.client import models as k8s

    kwargs.setdefault("name", task_id.replace("_", "-"))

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
            else:
                raise OperatorBuildError(f"{where} needs 'host_path' or 'pvc'")
            kwargs["volumes"].append(k8s.V1Volume(name=name, **source))
            kwargs["volume_mounts"].append(
                k8s.V1VolumeMount(
                    name=name,
                    mount_path=_require(item, "mount_path", where),
                    sub_path=item.get("sub_path"),
                    read_only=item.get("read_only", False),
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

    return KubernetesPodOperator(task_id=task_id, dag=dag, **kwargs)


@OperatorFactory.register("docker")
def _docker(task_id: str, dag: "DAG", mounts: List[Dict[str, Any]] = None, **kwargs: Any) -> "BaseOperator":
    """Run a container on a Docker daemon.

    The workers need to reach the daemon (``docker_url``, by default the local socket).
    YAML, besides any DockerOperator argument (image, command, environment, ...)::

        mounts:
          - {source: /host/data, target: /app/data, type: bind, read_only: false}
    """
    from airflow.providers.docker.operators.docker import DockerOperator
    from docker.types import Mount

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
