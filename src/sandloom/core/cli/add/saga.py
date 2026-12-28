"""``sandloom add saga`` — scaffold a saga and its stand-in command contract."""

from __future__ import annotations

from pathlib import Path

from .contract import add_contract
from .layout import (
    Layout,
    _check_name,
    _require_module,
    _stubs,
    _write,
    camel,
)


def add_saga(module: str, name: str, where: Layout) -> list[Path]:
    """``sandloom add saga <m> <name>``: a saga whose command step calls a ledger
    contract the module provides (replace it with the real provider)."""
    directory = _require_module(where, module)
    _check_name(name, "the saga name")
    ledger = f"{name}_ledger"
    created = add_contract(module, ledger, where)
    stem, _protocol, ref = _stubs().stub_names(f"{module}.{ledger}.v1")
    cls = camel(name)
    saga_imports = "\n".join(
        sorted(
            [
                "from sandloom.sdk import Contract",
                "from sandloom.sdk.sagas import Saga, local_step, step",
                f"from {where.generated_home(module)[1]}.{stem} import {ref}",
            ]
        )
    )
    sagas = f'''"""The {name} saga (ADR-0008): ``reserve``, then ``confirm``.

Replace the stand-in ledger contract (contracts.py) with the real provider's
command contract; the typed step names it through its generated reference.
"""

from datetime import timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel

{saga_imports}

ledger = Contract({ref})


class {cls}Input(BaseModel):
    owner_id: UUID
    amount: int


def _amount(ctx: Any) -> dict[str, Any]:
    return {{"amount": ctx.input.amount}}


async def _confirm(ctx: Any) -> dict[str, str]:
    return {{"owner_id": str(ctx.input.owner_id)}}


{name.upper()} = Saga(
    "{name}",
    version=1,
    input={cls}Input,
    deadline=timedelta(minutes=10),
    steps=[
        step("reserve", call=ledger.record, args=_amount, compensate=ledger.record),
        local_step("confirm", apply=_confirm, kind="pivot"),
    ],
)
'''
    created.append(_write(directory / "sagas.py", sagas))
    return created
