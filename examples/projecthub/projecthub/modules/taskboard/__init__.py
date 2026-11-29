"""Taskboard read module — owns the ``project_task_query_index`` projection.

It is a pure READ model: it owns no domain entity, only a denormalised index
built asynchronously from the projects/tasks modules' events (and rebuildable
through their read contracts). It never imports those modules: it uses the
generated event views from ``projecthub.shared.events`` and calls the read
contracts through their generated stubs (``projections.py``).

Its route, tables, declared projection (``TASKBOARD_INDEX`` in
``projections.py``) and planner read (``services/operations.py``) are all
auto-discovered by ``define_module``.
"""

from sandloom.sdk import define_module

register = define_module(
    __name__,
    version="0.1.0",
    depends_on=["projecthub.modules.projects", "projecthub.modules.tasks"],
    capabilities=["database", "eventbus"],
)
