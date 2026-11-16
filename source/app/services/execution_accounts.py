"""Explicit account metadata registration; never reads remote balances."""

from datetime import UTC, datetime

from sqlalchemy import select

from app.core.account_registration_schema import require_guard
from app.db.models.account import Account
from app.db.models.core_entities import Tenant
from app.db.models.eventing import EventStore
from app.domain.execution.contracts import identity, utc
from app.repositories.execution_journal import stored_utc
from app.schemas.execution_api import (
    AccountRegistration,
    AccountRegistrationReceipt,
    ExecutionAccountPage,
    ExecutionAccountRead,
)
from app.schemas.execution_import import body_hash, canonical

ACCOUNT_EVENT = "execution.account.registered.v1"


def _verified_registration(event, row, *, tenant_id, source):
    """Check receipt and account against the retained request and event envelope."""
    try:
        payload = event.payload
        if not isinstance(payload, dict):
            raise ValueError
        request = AccountRegistration.model_validate(payload.get("request"))
        receipt = AccountRegistrationReceipt.model_validate(payload.get("receipt"))
        key = body_hash((tenant_id, str(request.request_id)))
        account_id = "execution-account:" + key
        event_id = "execution-registration:" + key
        if (
            payload.get("request_hash") != body_hash(request)
            or event.event_id != event_id
            or event.event_type != ACCOUNT_EVENT
            or event.schema_version != 1
            or event.source != source
            or event.partition_key != account_id
            or event.idempotency_key != event_id
            or row is None
            or row.account_id != account_id
            or row.tenant_id != tenant_id
            or row.venue != request.venue
            or row.base_currency != request.reporting_currency
            or receipt.request_id != request.request_id
            or receipt.account.account_id != account_id
            or receipt.account.label != request.label
            or receipt.account.venue != request.venue
            or receipt.account.reporting_currency != request.reporting_currency
            or receipt.account.status != "ACTIVE"
            or receipt.account.registered_at != stored_utc(event.ts_event)
            or receipt.account.registered_at != stored_utc(event.ts_ingest)
            or receipt.account.registered_at != stored_utc(row.created_at)
        ):
            raise ValueError
    except (ValueError, TypeError, AttributeError, KeyError) as error:
        raise ValueError("ledger_persisted_account_registration_invalid") from error
    return request, receipt


class ExecutionAccountService:
    def __init__(self, manager, tenant_id, *, actor_id, clock=None):
        identity(tenant_id)
        identity(actor_id)
        self.manager, self.tenant_id, self.actor_id = manager, tenant_id, actor_id
        self.clock = clock or (lambda: datetime.now(UTC))
        self.source = "execution-accounts:" + body_hash(tenant_id)

    async def register(self, request: AccountRegistration):
        key = body_hash((self.tenant_id, str(request.request_id)))
        account_id, event_id = "execution-account:" + key, "execution-registration:" + key
        async with self.manager.writer_session() as session:
            await require_guard(session)
            if await session.get(Tenant, self.tenant_id) is None:
                raise ValueError("ledger_tenant_unavailable")
            previous = await session.get(EventStore, event_id)
            if previous is not None:
                row = await session.get(Account, account_id)
                original, receipt = _verified_registration(
                    previous, row, tenant_id=self.tenant_id, source=self.source
                )
                if original != request:
                    raise ValueError("ledger_request_identity_conflict")
                return receipt
            if await session.get(Account, account_id) is not None:
                raise ValueError("ledger_persisted_account_registration_invalid")
            accepted_at = self.clock()
            utc(accepted_at)
            row = Account(
                account_id=account_id,
                tenant_id=self.tenant_id,
                venue=request.venue,
                base_currency=request.reporting_currency,
                status="ACTIVE",
                created_at=accepted_at,
            )
            session.add(row)
            receipt = AccountRegistrationReceipt(
                request_id=request.request_id,
                recorded_by=self.actor_id,
                account=ExecutionAccountRead(
                    account_id=account_id,
                    label=request.label,
                    venue=request.venue,
                    reporting_currency=request.reporting_currency,
                    status="ACTIVE",
                    registered_at=accepted_at,
                ),
            )
            session.add(
                EventStore(
                    event_id=event_id,
                    event_type=ACCOUNT_EVENT,
                    schema_version=1,
                    source=self.source,
                    partition_key=account_id,
                    idempotency_key=event_id,
                    ts_event=accepted_at,
                    ts_ingest=accepted_at,
                    payload=dict(
                        request_hash=body_hash(request),
                        request=canonical(request),
                        receipt=receipt.model_dump(mode="json"),
                    ),
                )
            )
            await session.flush()
        return receipt

    async def list(self, *, limit=50, after=None):
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("ledger_history_limit_invalid")
        async with self.manager.session() as session:
            query = select(Account).where(Account.tenant_id == self.tenant_id)
            if after is not None:
                query = query.where(Account.account_id > after)
            rows = (
                await session.scalars(query.order_by(Account.account_id).limit(limit + 1))
            ).all()
            selected = rows[:limit]
            registrations = (
                await session.scalars(
                    select(EventStore).where(
                        EventStore.event_type == ACCOUNT_EVENT,
                        EventStore.source == self.source,
                        EventStore.partition_key.in_([row.account_id for row in selected]),
                    )
                )
            ).all()
            labels = {}
            selected_by_id = {row.account_id: row for row in selected}
            for event in registrations:
                if event.partition_key in labels:
                    raise ValueError("ledger_persisted_account_registration_invalid")
                _, receipt = _verified_registration(
                    event,
                    selected_by_id.get(event.partition_key),
                    tenant_id=self.tenant_id,
                    source=self.source,
                )
                labels[event.partition_key] = receipt.account.label
            if any(
                row.account_id.startswith("execution-account:") and row.account_id not in labels
                for row in selected
            ):
                raise ValueError("ledger_persisted_account_registration_invalid")
            values = tuple(
                ExecutionAccountRead(
                    account_id=row.account_id,
                    label=labels.get(row.account_id, row.venue + " · " + row.base_currency),
                    venue=row.venue,
                    reporting_currency=row.base_currency,
                    status=row.status,
                    registered_at=stored_utc(row.created_at),
                )
                for row in selected
            )
            return ExecutionAccountPage(
                items=values, next_cursor=selected[-1].account_id if len(rows) > limit else None
            )
