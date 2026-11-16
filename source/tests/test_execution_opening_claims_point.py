"""Real retained journal -> complete capture -> independent historical claim balances."""

from dataclasses import asdict, replace
from datetime import timedelta, timezone
from decimal import Inexact, localcontext
from fractions import Fraction
from uuid import uuid4

import pytest
from test_execution_boundary_journal import boundary_data
from test_execution_report_contracts import EVIDENCE, NOW, command
from test_execution_report_journal import basis_journal as basis_journal
from test_execution_report_journal import journal as journal
from test_execution_settlement import allocation, component, group

from app.schemas.execution_capture import ReconstructionReadPlan
from app.schemas.execution_cash import CashImport
from app.services.execution_capture_reader import ReconstructionCaptureReader
from app.services.execution_cash import CashJournalService
from app.services.execution_opening_claims import reconcile_opening_claims
from app.services.execution_opening_claims_point import project_opening_claims_at

pytestmark = pytest.mark.asyncio
END = NOW + timedelta(hours=1)


def amount(value):
    return Fraction(value.numerator, value.denominator)


async def opening(journal, amounts=("100",), *, complete=True, sources=None):
    _, inputs, _, _ = journal
    data, _ = await boundary_data(journal)
    original = data["declarations"]["claims_opening"]["claims"][0]
    data["declarations"]["claims_opening"].update(
        complete_account_claim_set=complete,
        claims=[
            dict(
                original,
                claim_id="claim-" + str(i),
                source_claim_id="source-" + str(i),
                source=(sources or ["synthetic"] * len(amounts))[i],
                signed_amount=value,
            )
            for i, value in enumerate(amounts)
        ],
    )
    return await inputs.get((await inputs.append(command(data))).fact_id)


async def selected(journal, decl, rows, *, name="selection", mappings=None, groups=None):
    """Publish the original full-hour window, including later actual events."""
    _, inputs, _, _ = journal
    groups = (
        groups
        if groups is not None
        else [
            group(
                [allocation(str(row.event.wallet_delta), name="alloc-" + str(i), purpose="OTHER")],
                name=row.fact_id,
            )
            for i, row in enumerate(rows)
        ]
    )
    links = (
        mappings
        if mappings is not None
        else [
            dict(
                allocation_id=item["allocation_id"],
                opening_declaration_fact_id=decl.fact_id,
                opening_claim_id="claim-0",
            )
            for event in groups
            for item in event["allocations"]
            if item["purpose"] == "OTHER"
        ]
    )
    fact = dict(
        kind="SETTLEMENT_SELECTION",
        account_id="a",
        source="classification",
        input_id=name,
        selection=dict(
            version="settlement-selection-v2",
            selection_id=name,
            account_id="a",
            source="classification",
            from_exclusive=NOW,
            through_inclusive=END,
            groups=groups,
            claim_mappings=links,
        ),
    )
    return await inputs.get((await inputs.append(command(fact))).fact_id)


async def capture(journal, decl, selections=(), *, page_size=2, additional_positions=()):
    manager, _, clock, _ = journal
    plan = ReconstructionReadPlan(
        account_id="a",
        period_start=NOW,
        period_end=END,
        known_as_of=clock[0],
        declaration_fact_id=decl.fact_id,
        selection_fact_ids=[row.fact_id for row in selections],
        additional_position_fact_ids=additional_positions,
    )
    return await ReconstructionCaptureReader(
        manager, "t", clock=lambda: clock[0], page_size=page_size
    ).capture(plan)


async def payment(journal, name="cash", value="40", *, minute=30, **changes):
    return await add_money(
        journal,
        name,
        kind="SETTLEMENT",
        at=NOW + timedelta(minutes=minute),
        wallet_delta=value,
        **changes,
    )


async def add_money(journal, name, *, kind="SETTLEMENT", at=None, **changes):
    manager, _, clock, _ = journal
    service = CashJournalService(
        manager, "t", actor_id="actor", cursor_key=b"x" * 32, clock=lambda: clock[0]
    )
    request = CashImport(
        request_id=uuid4(),
        evidence=EVIDENCE,
        event=dict(
            account_id="a",
            source="synthetic",
            event_id=name,
            kind=kind,
            currency="USDT",
            wallet_delta="1",
            effective_at=at or NOW + timedelta(minutes=30),
        )
        | changes,
    )
    return await service.get((await service.append(request)).fact_id)


@pytest.mark.parametrize(
    "initial,pay,residual",
    [
        ("100", "40", 60),
        ("100", "100", 0),
        ("-100", "-40", -60),
        ("-100", "-100", 0),
    ],
)
async def test_future_payment_does_not_change_opening_and_original_published_window(
    journal, initial, pay, residual
):
    decl = await opening(journal, [initial])
    cash = await payment(journal, value=pay)
    choice = await selected(journal, decl, [cash])
    before = choice.model_dump_json(), cash.model_dump_json()
    actual = await capture(journal, decl, [choice])
    first = project_opening_claims_at(actual, valuation_at=NOW)
    last = project_opening_claims_at(actual, valuation_at=END)
    assert first.selected_payments_valid and last.selected_payments_valid
    assert amount(first.native_totals[0].residual_net) == Fraction(initial)
    assert amount(last.native_totals[0].residual_net) == residual
    assert first.views == () and first.original_selection_fact_ids == (choice.fact_id,)
    view = last.views[0]
    assert (
        view.original_fact_id == choice.fact_id
        and view.original_economic_hash == choice.economic_hash
    )
    assert view.original_known_at == choice.known_at
    assert view.original_from_exclusive == view.budget_from_exclusive == NOW
    assert view.original_through_inclusive == END == view.budget_through_inclusive
    assert view.status == "internal_projection_not_published_fact"
    assert first.input_hash != last.input_hash
    assert first.capture_facts_digest == last.capture_facts_digest == actual.seal.facts_digest
    _, inputs, _, _ = journal
    reread = await inputs.get(choice.fact_id)
    assert before == (reread.model_dump_json(), actual.cash_events[0].model_dump_json())
    full = reconcile_opening_claims(
        decl,
        [choice],
        cash_events=[cash],
        specifications=actual.header.specifications,
        positions=actual.header.positions,
        as_of=END,
        known_as_of=actual.header.plan.known_as_of,
    )
    assert amount(full.claims[0].remaining_opening_claim) == residual
    assert not {"equity", "period_pnl", "realized_pnl", "new_cash"} & asdict(last).keys()


async def test_historical_view_includes_actual_cash_at_the_inclusive_point_not_after_it(journal):
    decl = await opening(journal)
    cash = await payment(journal)
    choice = await selected(journal, decl, [cash])
    actual = await capture(journal, decl, [choice])
    earlier = project_opening_claims_at(actual, valuation_at=NOW + timedelta(minutes=29))
    point = project_opening_claims_at(actual, valuation_at=NOW + timedelta(minutes=30))
    assert amount(earlier.native_totals[0].residual_net) == 100
    assert amount(point.native_totals[0].residual_net) == 60
    assert point.views[0].budget_through_inclusive == NOW + timedelta(minutes=30)
    assert point.views[0].original_through_inclusive == END
    assert point.views[0].cash_fact_ids == (cash.fact_id,)


@pytest.mark.parametrize("one_document", [True, False])
async def test_fragments_share_claim_budget_across_published_versions(journal, one_document):
    decl = await opening(journal)
    cash = [
        await payment(journal, "first", "40", minute=20),
        await payment(journal, "second", "60", minute=50),
    ]
    selections = (
        [await selected(journal, decl, cash)]
        if one_document
        else [
            await selected(journal, decl, [row], name="selection-" + str(i))
            for i, row in enumerate(cash)
        ]
    )
    actual = await capture(journal, decl, selections, page_size=1)
    mid = project_opening_claims_at(actual, valuation_at=NOW + timedelta(minutes=30))
    last = project_opening_claims_at(actual, valuation_at=END)
    assert mid.selected_payments_valid and last.selected_payments_valid
    assert amount(mid.native_totals[0].residual_net) == 60
    assert amount(last.native_totals[0].residual_net) == 0
    assert amount(last.claims[0].validated_selected_payments) == 100
    assert len(last.claims[0].allocation_keys) == 2


async def test_later_global_overpayment_does_not_erase_valid_earlier_point(journal):
    decl = await opening(journal)
    rows = [
        await payment(journal, "first", "60", minute=20),
        await payment(journal, "second", "60", minute=50),
    ]
    choices = [
        await selected(journal, decl, [row], name="part-" + str(i)) for i, row in enumerate(rows)
    ]
    actual = await capture(journal, decl, choices)
    mid = project_opening_claims_at(actual, valuation_at=NOW + timedelta(minutes=30))
    last = project_opening_claims_at(actual, valuation_at=END)
    assert mid.selected_payments_valid and amount(mid.native_totals[0].residual_net) == 40
    assert not last.selected_payments_valid and last.native_totals is None
    assert "point_claim_budget_exceeded" in {i.code for i in last.issues}


async def test_future_duplicate_classifications_only_invalidate_the_future_point(journal):
    decl = await opening(journal)
    cash = await payment(journal)
    choices = [await selected(journal, decl, [cash], name="version-" + str(i)) for i in range(2)]
    actual = await capture(journal, decl, choices)
    first = project_opening_claims_at(actual, valuation_at=NOW)
    last = project_opening_claims_at(actual, valuation_at=END)
    assert first.selected_payments_valid and amount(first.native_totals[0].residual_net) == 100
    assert last.native_totals is None and not last.selected_payments_valid
    assert "point_cash_classified_twice" in {i.code for i in last.issues}
    assert amount(last.claims[0].validated_selected_payments) == 0


async def test_future_mapping_to_another_real_declaration_is_not_used_for_this_opening(journal):
    decl = await opening(journal)
    data = decl.fact.model_dump()
    data["input_id"] = data["declarations"]["universe"]["declaration_id"] = "another"
    _, inputs, _, _ = journal
    other = await inputs.get((await inputs.append(command(data))).fact_id)
    cash = await payment(journal)
    choice = await selected(journal, other, [cash])
    actual = await capture(journal, decl, [choice])
    first = project_opening_claims_at(actual, valuation_at=NOW)
    last = project_opening_claims_at(actual, valuation_at=END)
    assert first.selected_payments_valid
    assert last.native_totals is None
    assert "point_claim_reference_mismatch" in {i.code for i in last.issues}


@pytest.mark.parametrize("classified", [False, True])
async def test_unclassified_and_unmapped_other_cash_never_become_complete_zero(journal, classified):
    decl = await opening(journal)
    cash = await payment(journal)
    choices = [await selected(journal, decl, [cash], mappings=[])] if classified else []
    actual = await capture(journal, decl, choices)
    first = project_opening_claims_at(actual, valuation_at=NOW)
    last = project_opening_claims_at(actual, valuation_at=END)
    assert first.selected_payments_valid and last.native_totals is None
    expected = (
        "settlement_purpose_unresolved" if classified else "point_cash_classification_missing"
    )
    assert expected in {i.code for i in last.issues}
    assert amount(last.claims[0].residual_if_selected_payments_complete) == 100


@pytest.mark.parametrize("complete", [False, True])
async def test_empty_explicit_claim_set_differs_from_an_incomplete_set(journal, complete):
    decl = await opening(journal, [], complete=complete)
    last = project_opening_claims_at(await capture(journal, decl), valuation_at=END)
    assert last.claims == ()
    assert last.selected_payments_valid is complete
    assert last.native_totals == (() if complete else None)
    assert bool(last.issues) is not complete
    assert (
        "cash_coverage" in last.required_next_checks
        and "account_equity" in last.required_next_checks
    )


async def test_gross_opposite_claims_are_retained_when_native_net_is_zero(journal):
    decl = await opening(journal, ["100", "-100"])
    actual = await capture(journal, decl)
    first = project_opening_claims_at(actual, valuation_at=NOW)
    assert first.selected_payments_valid and len(first.claims) == 2
    assert amount(first.native_totals[0].residual_net) == 0
    assert amount(first.native_totals[0].residual_gross_magnitude) == 200


async def test_netted_payment_99_settles_claim_100_and_fee_minus_one_without_new_cash(journal):
    decl = await opening(journal)
    cash = await payment(journal, value="99")
    groups = [
        group(
            [
                allocation("100", purpose="OTHER", component_id="gross"),
                allocation("-1", name="fee", purpose="FEE_COMPONENT", component_id="fee"),
            ],
            name=cash.fact_id,
            components=[component("gross", "100"), component("fee", "-1")],
        )
    ]
    choice = await selected(journal, decl, [cash], groups=groups)
    actual = await capture(journal, decl, [choice])
    first = project_opening_claims_at(actual, valuation_at=NOW)
    last = project_opening_claims_at(actual, valuation_at=END)
    assert last.selected_payments_valid
    assert amount(last.claims[0].validated_selected_payments) == 100
    assert amount(last.native_totals[0].residual_net) == 0
    # Independent one-currency slice: cash is actual 99, not gross 100 plus 99.
    assert Fraction(1000) + amount(first.native_totals[0].residual_net) == 1100
    assert (
        Fraction(1000)
        + Fraction(cash.event.wallet_delta)
        + amount(last.native_totals[0].residual_net)
        == 1099
    )
    assert len(actual.cash_events) == 1 and actual.cash_events[0] == cash


async def test_other_cash_kinds_are_not_reclassified_as_claim_payments(journal):
    decl = await opening(journal)
    await add_money(journal, "fee", kind="FEE", wallet_delta="-1")
    await add_money(journal, "funding", kind="FUNDING", wallet_delta="2")
    await add_money(
        journal, "deposit", kind="TRANSFER", wallet_delta="500", transfer_scope="EXTERNAL"
    )
    last = project_opening_claims_at(await capture(journal, decl), valuation_at=END)
    assert last.selected_payments_valid and amount(last.native_totals[0].residual_net) == 100


async def test_overlap_is_checked_across_real_source_documents_at_each_point(journal):
    decl = await opening(journal, ["100", "100"], sources=["synthetic", "second"])
    rows = [
        await payment(journal, "one", minute=20),
        await payment(journal, "two", minute=50, source="second"),
    ]
    choices = [await selected(journal, decl, [rows[0]], name="one")]
    choices.append(
        await selected(
            journal,
            decl,
            [rows[1]],
            name="two",
            mappings=[
                dict(
                    allocation_id="alloc-0",
                    opening_declaration_fact_id=decl.fact_id,
                    opening_claim_id="claim-1",
                )
            ],
        )
    )
    actual = await capture(journal, decl, choices)
    mid = project_opening_claims_at(actual, valuation_at=NOW + timedelta(minutes=30))
    last = project_opening_claims_at(actual, valuation_at=END)
    assert mid.selected_payments_valid
    assert last.native_totals is None
    assert "point_source_overlap_unresolved:USDT" in {i.code for i in last.issues}


async def test_native_precision_does_not_depend_on_decimal_context(journal):
    decl = await opening(journal, ["0.000000000000000003"])
    cash = await payment(journal, value="0.000000000000000001")
    choice = await selected(journal, decl, [cash])
    actual = await capture(journal, decl, [choice])
    expected = project_opening_claims_at(actual, valuation_at=END)
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        result = project_opening_claims_at(actual, valuation_at=END)
    assert result == expected and result.selected_payments_valid
    assert amount(result.native_totals[0].residual_net) == Fraction(2, 10**18)


@pytest.mark.parametrize(
    "point", [NOW - timedelta(microseconds=1), END + timedelta(microseconds=1)]
)
async def test_outside_capture_points_are_rejected(journal, point):
    actual = await capture(journal, await opening(journal))
    with pytest.raises(ValueError, match="opening_point_outside_capture_period"):
        project_opening_claims_at(actual, valuation_at=point)


async def test_non_utc_point_and_incomplete_or_corrupt_capture_are_rejected(journal):
    decl = await opening(journal)
    await payment(journal)
    actual = await capture(journal, decl)
    for point in [NOW.replace(tzinfo=None), NOW.astimezone(timezone(timedelta(hours=8)))]:
        with pytest.raises(ValueError):
            project_opening_claims_at(actual, valuation_at=point)
    with pytest.raises(ValueError, match="capture_complete_object_required"):
        project_opening_claims_at(actual.header, valuation_at=END)
    with pytest.raises(ValueError, match="capture_seal_count_mismatch"):
        project_opening_claims_at(replace(actual, cash_events=()), valuation_at=END)


async def test_ordered_capture_and_repeated_projection_are_deterministic(journal):
    decl = await opening(journal)
    rows = [
        await payment(journal, "first", "40", minute=20),
        await payment(journal, "second", "60", minute=50),
    ]
    choices = [await selected(journal, decl, [row], name=str(i)) for i, row in enumerate(rows)]
    one = await capture(journal, decl, choices, page_size=1)
    two = await capture(journal, decl, choices, page_size=5)
    left = project_opening_claims_at(one, valuation_at=END)
    right = project_opening_claims_at(two, valuation_at=END)
    assert one == two and left == right
    assert left == project_opening_claims_at(one, valuation_at=END)
    reversed_plan = await capture(journal, decl, choices[::-1])
    reordered = project_opening_claims_at(reversed_plan, valuation_at=END)
    assert reordered.claims == left.claims and reordered.views == left.views
    assert reordered.native_totals == left.native_totals
    # The exact original read plan is retained in the capture's identity.
    assert reordered.capture_header_hash != left.capture_header_hash
