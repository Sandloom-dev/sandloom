"""The ``sandloom dev`` subcommands (see :mod:`sandloom.core.cli.dev`).

Thin re-export facade over the cohesive lifecycle modules in this package:
:mod:`~sandloom.core.cli.dev.context`, :mod:`~sandloom.core.cli.dev.external`,
:mod:`~sandloom.core.cli.dev.up`, :mod:`~sandloom.core.cli.dev.status`,
:mod:`~sandloom.core.cli.dev.run`, and :mod:`~sandloom.core.cli.dev.lifecycle`.
"""

from __future__ import annotations

from sandloom.core.cli.dev import (
    docker,
    envfile,
    errors,
    ports,
    process,
    services,
)
from sandloom.core.cli.dev.context import (
    _READ_SELECTION as _READ_SELECTION,
)
from sandloom.core.cli.dev.context import (
    _SELECTION_SENTINEL as _SELECTION_SENTINEL,
)
from sandloom.core.cli.dev.context import (
    ACTIVE_SECONDS as ACTIVE_SECONDS,
)
from sandloom.core.cli.dev.context import (
    DEFAULT_APP_PORT as DEFAULT_APP_PORT,
)
from sandloom.core.cli.dev.context import (
    DOCKER_PORT_HOLDERS as DOCKER_PORT_HOLDERS,
)
from sandloom.core.cli.dev.context import (
    LEFTOVER_KILL_SECONDS as LEFTOVER_KILL_SECONDS,
)
from sandloom.core.cli.dev.context import (
    LEFTOVER_STOP_SECONDS as LEFTOVER_STOP_SECONDS,
)
from sandloom.core.cli.dev.context import (
    NO_KV_URL as NO_KV_URL,
)
from sandloom.core.cli.dev.context import (
    PORT_SETTLE_SECONDS as PORT_SETTLE_SECONDS,
)
from sandloom.core.cli.dev.context import (
    PORT_SETTLE_STEP as PORT_SETTLE_STEP,
)
from sandloom.core.cli.dev.context import (
    RUN_FILE as RUN_FILE,
)
from sandloom.core.cli.dev.context import (
    STALE_TEST_DAYS as STALE_TEST_DAYS,
)
from sandloom.core.cli.dev.context import (
    STATE_COMPOSE as STATE_COMPOSE,
)
from sandloom.core.cli.dev.context import (
    STATE_ENV as STATE_ENV,
)
from sandloom.core.cli.dev.context import (
    STOPPING_SECONDS as STOPPING_SECONDS,
)
from sandloom.core.cli.dev.context import (
    CompositionSelection as CompositionSelection,
)
from sandloom.core.cli.dev.context import (
    Context as Context,
)
from sandloom.core.cli.dev.context import (
    DevError as DevError,
)
from sandloom.core.cli.dev.context import (
    UpOptions as UpOptions,
)
from sandloom.core.cli.dev.context import (
    _checkout_locks as _checkout_locks,
)
from sandloom.core.cli.dev.context import (
    _confirm as _confirm,
)
from sandloom.core.cli.dev.context import (
    _external_indexes as _external_indexes,
)
from sandloom.core.cli.dev.context import (
    _infra_lines as _infra_lines,
)
from sandloom.core.cli.dev.context import (
    _live_recorded as _live_recorded,
)
from sandloom.core.cli.dev.context import (
    _own_database_url as _own_database_url,
)
from sandloom.core.cli.dev.context import (
    _print_summary as _print_summary,
)
from sandloom.core.cli.dev.context import (
    _read_block as _read_block,
)
from sandloom.core.cli.dev.context import (
    _record_children as _record_children,
)
from sandloom.core.cli.dev.context import (
    _recorded_children as _recorded_children,
)
from sandloom.core.cli.dev.context import (
    _schema_from_models as _schema_from_models,
)
from sandloom.core.cli.dev.context import (
    _sha as _sha,
)
from sandloom.core.cli.dev.context import (
    _sticky_app_port as _sticky_app_port,
)
from sandloom.core.cli.dev.context import (
    allocate_indexes as allocate_indexes,
)
from sandloom.core.cli.dev.context import (
    app_port as app_port,
)
from sandloom.core.cli.dev.context import (
    app_target as app_target,
)
from sandloom.core.cli.dev.context import (
    app_url as app_url,
)
from sandloom.core.cli.dev.context import (
    checkout_row as checkout_row,
)
from sandloom.core.cli.dev.context import (
    checkout_urls as checkout_urls,
)
from sandloom.core.cli.dev.context import (
    composition_selection as composition_selection,
)
from sandloom.core.cli.dev.context import (
    ensure_app_port as ensure_app_port,
)
from sandloom.core.cli.dev.context import (
    free_port as free_port,
)
from sandloom.core.cli.dev.context import (
    in_ci as in_ci,
)
from sandloom.core.cli.dev.context import (
    keyed_problem as keyed_problem,
)
from sandloom.core.cli.dev.context import (
    live_run as live_run,
)
from sandloom.core.cli.dev.context import (
    other_active as other_active,
)
from sandloom.core.cli.dev.context import (
    port_holder as port_holder,
)
from sandloom.core.cli.dev.context import (
    port_listener as port_listener,
)
from sandloom.core.cli.dev.context import (
    row_selection as row_selection,
)
from sandloom.core.cli.dev.context import (
    run_file as run_file,
)
from sandloom.core.cli.dev.context import (
    stack_service as stack_service,
)
from sandloom.core.cli.dev.context import (
    stop_leftovers as stop_leftovers,
)
from sandloom.core.cli.dev.context import (
    stored_external as stored_external,
)
from sandloom.core.cli.dev.context import (
    test_urls as test_urls,
)
from sandloom.core.cli.dev.context import (
    write_checkout_files as write_checkout_files,
)
from sandloom.core.cli.dev.context import (
    write_state_env as write_state_env,
)
from sandloom.core.cli.dev.external import (
    REWRITE_PENDING as REWRITE_PENDING,
)
from sandloom.core.cli.dev.external import (
    _claim_external as _claim_external,
)
from sandloom.core.cli.dev.external import (
    _owned_external as _owned_external,
)
from sandloom.core.cli.dev.external import (
    check_external as check_external,
)
from sandloom.core.cli.dev.external import (
    dev_mark as dev_mark,
)
from sandloom.core.cli.dev.external import (
    external_down as external_down,
)
from sandloom.core.cli.dev.external import (
    local_login as local_login,
)
from sandloom.core.cli.dev.external import (
    local_servers as local_servers,
)
from sandloom.core.cli.dev.external import (
    up_external as up_external,
)
from sandloom.core.cli.dev.lifecycle import (
    _down_refusal as _down_refusal,
)
from sandloom.core.cli.dev.lifecycle import (
    _prune_checkouts as _prune_checkouts,
)
from sandloom.core.cli.dev.lifecycle import (
    _prune_test_databases as _prune_test_databases,
)
from sandloom.core.cli.dev.lifecycle import (
    down as down,
)
from sandloom.core.cli.dev.lifecycle import (
    logs as logs,
)
from sandloom.core.cli.dev.lifecycle import (
    prune as prune,
)
from sandloom.core.cli.dev.lifecycle import (
    reset as reset,
)
from sandloom.core.cli.dev.locks import FileLock as FileLock
from sandloom.core.cli.dev.locks import pid_alive as pid_alive
from sandloom.core.cli.dev.run import (
    BANNER_TIMEOUT as BANNER_TIMEOUT,
)
from sandloom.core.cli.dev.run import (
    BEAT_SCHEDULE as BEAT_SCHEDULE,
)
from sandloom.core.cli.dev.run import (
    RECREATE_ON_MODEL_CHANGE_ENV as RECREATE_ON_MODEL_CHANGE_ENV,
)
from sandloom.core.cli.dev.run import (
    WORKER_INSTANCE_ENV as WORKER_INSTANCE_ENV,
)
from sandloom.core.cli.dev.run import (
    WORKER_POOL as WORKER_POOL,
)
from sandloom.core.cli.dev.run import (
    WORKER_POOL_NOTE as WORKER_POOL_NOTE,
)
from sandloom.core.cli.dev.run import (
    _prefork_unavailable as _prefork_unavailable,
)
from sandloom.core.cli.dev.run import (
    _serve as _serve,
)
from sandloom.core.cli.dev.run import (
    _stop_app as _stop_app,
)
from sandloom.core.cli.dev.run import (
    _StopClock as _StopClock,
)
from sandloom.core.cli.dev.run import (
    _wait_app as _wait_app,
)
from sandloom.core.cli.dev.run import (
    announce_when_up as announce_when_up,
)
from sandloom.core.cli.dev.run import (
    background_argv as background_argv,
)
from sandloom.core.cli.dev.run import (
    background_env as background_env,
)
from sandloom.core.cli.dev.run import (
    background_instances as background_instances,
)
from sandloom.core.cli.dev.run import (
    background_modules as background_modules,
)
from sandloom.core.cli.dev.run import (
    background_note as background_note,
)
from sandloom.core.cli.dev.run import (
    background_started_note as background_started_note,
)
from sandloom.core.cli.dev.run import (
    banner as banner,
)
from sandloom.core.cli.dev.run import (
    run as run,
)
from sandloom.core.cli.dev.run import (
    services_reachable as services_reachable,
)
from sandloom.core.cli.dev.state import (
    CheckoutRow as CheckoutRow,
)
from sandloom.core.cli.dev.state import (
    State as State,
)
from sandloom.core.cli.dev.state import (
    load_registry as load_registry,
)
from sandloom.core.cli.dev.state import (
    load_state as load_state,
)
from sandloom.core.cli.dev.state import (
    save_registry as save_registry,
)
from sandloom.core.cli.dev.state import (
    save_state as save_state,
)
from sandloom.core.cli.dev.status import (
    status as status,
)
from sandloom.core.cli.dev.status import (
    status_data as status_data,
)
from sandloom.core.cli.dev.up import (
    _apply_compose_file as _apply_compose_file,
)
from sandloom.core.cli.dev.up import (
    _finish_up as _finish_up,
)
from sandloom.core.cli.dev.up import (
    _probe as _probe,
)
from sandloom.core.cli.dev.up import (
    _rewrite_checkouts as _rewrite_checkouts,
)
from sandloom.core.cli.dev.up import (
    _same_services as _same_services,
)
from sandloom.core.cli.dev.up import (
    assign_ports as assign_ports,
)
from sandloom.core.cli.dev.up import (
    ports_needed as ports_needed,
)
from sandloom.core.cli.dev.up import (
    reconcile as reconcile,
)
from sandloom.core.cli.dev.up import (
    registry_stale as registry_stale,
)
from sandloom.core.cli.dev.up import (
    reregister_ports as reregister_ports,
)
from sandloom.core.cli.dev.up import (
    up as up,
)
from sandloom.core.cli.inspection.model import INDEX

# Re-exported module/constant aliases kept for callers and tests.
_docker = docker
_envfile = envfile
_errors = errors
_ports = ports
_process = process
_services = services
INSPECTION_INDEX = INDEX

__all__ = [
    "Context",
    "DevError",
    "UpOptions",
    "allocate_indexes",
    "announce_when_up",
    "banner",
    "check_external",
    "dev_mark",
    "app_port",
    "app_url",
    "assign_ports",
    "checkout_urls",
    "down",
    "ensure_app_port",
    "in_ci",
    "local_servers",
    "logs",
    "other_active",
    "port_listener",
    "ports_needed",
    "prune",
    "reconcile",
    "registry_stale",
    "reregister_ports",
    "reset",
    "run",
    "services_reachable",
    "status",
    "status_data",
    "test_urls",
    "up",
    "up_external",
    "write_checkout_files",
]
