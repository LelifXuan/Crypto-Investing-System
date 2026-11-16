"""Tenant-bound immutable report reads with result/ratio/origin consistency checks."""

from sqlalchemy import func, select

from app.db.models.execution_equity_reports import (
    EquityReportAmount,
    EquityReportFact,
    EquityReportImport,
)
from app.repositories.execution_journal import JournalRepository, stored_utc
from app.schemas.execution_equity_api import EquityPeriodValue
from app.schemas.execution_equity_reports import (
    EquityCapture,
    EquityReportPublication,
    EquityReportReceipt,
    PublishedEquityReport,
)
from app.schemas.execution_import import body_hash


def payload(model):
    return model.model_dump(mode="json")


def report_identifier(tenant, account, client_report_id):
    return "ledger-equity-report:" + body_hash((tenant, account, client_report_id))


def report_economic_hash(client_report_id, selection, formula_version):
    return body_hash(
        dict(
            client_report_id=client_report_id,
            selection=payload(selection),
            formula_version=formula_version,
        )
    )


def ratio_values(value, path=""):
    result = {}
    if isinstance(value, dict):
        if set(value) == {"numerator", "denominator", "decimal"}:
            result[path] = (value["numerator"], value["denominator"], value["decimal"])
        else:
            for key, child in value.items():
                result.update(
                    ratio_values(child, path + "/" + key.replace("~", "~0").replace("/", "~1"))
                )
    elif isinstance(value, list):
        for index, child in enumerate(value):
            result.update(ratio_values(child, path + "/" + str(index)))
    return result


def checked_receipt(row, tenant_id):
    request = EquityReportPublication.model_validate(row.request_payload)
    result = EquityReportReceipt.model_validate(row.result_payload)
    if not (
        row.tenant_id == tenant_id
        and str(request.request_id) == row.request_id
        and request.request_id == result.request_id
        and request.selection.account_id == row.account_id
        and body_hash(payload(request)) == row.request_hash == body_hash(row.request_payload)
        and body_hash(payload(result)) == row.result_hash == body_hash(row.result_payload)
        and result.recorded_by == row.recorded_by
        and result.accepted_at == stored_utc(row.accepted_at)
    ):
        raise ValueError("equity_report_persisted_receipt_corrupt")
    return request, result


class EquityReportRepository(JournalRepository):
    async def receipt(self, request_id):
        return await self.session.get(EquityReportImport, (self.tenant_id, str(request_id)))

    async def by_id(self, report_id):
        return await self.session.scalar(
            select(EquityReportFact).where(
                EquityReportFact.tenant_id == self.tenant_id,
                EquityReportFact.report_id == report_id,
            )
        )

    async def named(self, account_id, client_report_id):
        return await self.session.scalar(
            select(EquityReportFact).where(
                EquityReportFact.tenant_id == self.tenant_id,
                EquityReportFact.account_id == account_id,
                EquityReportFact.client_report_id == client_report_id,
            )
        )

    async def latest_acceptance(self, account_id):
        return await self.session.scalar(
            select(func.max(EquityReportImport.accepted_at)).where(
                EquityReportImport.tenant_id == self.tenant_id,
                EquityReportImport.account_id == account_id,
            )
        )

    async def read(self, row):
        capture = EquityCapture.model_validate(row.capture_payload)
        result = EquityPeriodValue.model_validate(row.result_payload)
        selected = capture.selection
        if not (
            row.tenant_id == self.tenant_id
            and row.account_id == selected.account_id == result.account_id
            and row.report_id
            == report_identifier(self.tenant_id, row.account_id, row.client_report_id)
            and row.formula_version == result.formula_version
            and row.economic_hash
            == report_economic_hash(row.client_report_id, selected, row.formula_version)
            and body_hash(payload(capture)) == row.input_hash == body_hash(row.capture_payload)
            and body_hash(payload(result)) == row.result_hash == body_hash(row.result_payload)
            and stored_utc(row.period_start) == selected.period_start == result.period_start
            and stored_utc(row.period_end) == selected.period_end == result.period_end
            and stored_utc(row.known_as_of) == selected.known_as_of == result.known_as_of
            and selected.known_as_of <= stored_utc(row.published_at)
        ):
            raise ValueError("equity_report_persisted_fact_corrupt")
        children = list(
            await self.session.scalars(
                select(EquityReportAmount).where(
                    EquityReportAmount.report_id == row.report_id,
                )
            )
        )
        amounts = {
            item.amount_path: (item.numerator, item.denominator, item.decimal) for item in children
        }
        if amounts != ratio_values(row.result_payload):
            raise ValueError("equity_report_persisted_amount_corrupt")
        origin = await self.receipt(row.origin_request_id)
        if origin is None:
            raise ValueError("equity_report_origin_missing")
        command, receipt = checked_receipt(origin, self.tenant_id)
        if not (
            receipt.status == "created"
            and receipt.report_id == row.report_id
            and str(command.request_id) == row.origin_request_id
            and command.client_report_id == row.client_report_id
            and command.selection == selected
            and receipt.published_at == stored_utc(row.published_at) == receipt.accepted_at
            and receipt.recorded_by == row.recorded_by
        ):
            raise ValueError("equity_report_origin_mismatch")
        return PublishedEquityReport(
            report_id=row.report_id,
            sequence=row.sequence,
            client_report_id=row.client_report_id,
            account_id=row.account_id,
            formula_version=row.formula_version,
            selection=selected,
            input_hash=row.input_hash,
            result_hash=row.result_hash,
            published_at=stored_utc(row.published_at),
            recorded_by=row.recorded_by,
            origin_request_id=command.request_id,
            result=result,
        ), capture
