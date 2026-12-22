"""Makes the user with which the data portal reads Airflow, and gives it exactly the rights in READS.

Run it with the Python of Airflow, next to its metadata database. It can run again and again: afterwards the
role, the user and its password are what this file and the environment say, whatever they were before.

The built-in role Viewer is not used: it also reads the logs of the tasks, what they leave for each other
(XCom), the code of the DAGs, pools, datasets and import errors. The test of the portal,
portal/server/integration/test_airflow.py, asks the real Airflow what this user can and cannot do.

When its web pages start, Airflow adds one right by itself to every role that is not built in: to open them.
They show this user the same DAGs, runs and tasks.

    PORTAL_READER_USER       name of the user (default: portal)
    PORTAL_READER_PASSWORD   its password, never an argument: other processes can read those
"""

from __future__ import annotations

import os
import sys
from typing import Any

ROLE = "portal_reader"
READS = ("DAGs", "DAG Runs", "Task Instances")


class NotOursError(Exception):
    """There is a user with this name that somebody else made."""


def sync_role(security: Any) -> Any:
    role = security.add_role(ROLE)
    wanted = [security.create_permission("can_read", resource) for resource in READS]
    if role is None or None in wanted:
        raise RuntimeError(f"Airflow could not make the role {ROLE}: its log above says why")
    for permission in [one for one in role.permissions if one not in wanted]:
        security.remove_permission_from_role(role, permission)
    for permission in wanted:
        security.add_permission_to_role(role, permission)
    return role


def sync_user(security: Any, name: str, password: str) -> None:
    role = sync_role(security)
    user = security.find_user(username=name)
    if user is None:
        made = security.add_user(name, "Data", "portal", f"{name}@portal.invalid", role, password=password)
        if not made:
            raise RuntimeError(f"Airflow could not make the user {name}: its log above says why")
        return
    # Without this check, the name of an administrator here would take their account.
    if role not in user.roles:
        raise NotOursError(f"the user {name} exists and does not belong to the portal: choose another name")
    user.roles = [role]
    user.active = True
    security.reset_password(user.id, password)


def main() -> int:
    name = os.environ.get("PORTAL_READER_USER") or "portal"
    password = os.environ.get("PORTAL_READER_PASSWORD")
    if not password:
        print("PORTAL_READER_PASSWORD is empty", file=sys.stderr)
        return 2
    from airflow.providers.fab.auth_manager.cli_commands.utils import get_application_builder

    with get_application_builder() as builder:
        try:
            sync_user(builder.sm, name, password)
        except NotOursError as error:
            print(error, file=sys.stderr)
            return 2
    print(f"The user {name} reads {', '.join(READS)}, and nothing else.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
