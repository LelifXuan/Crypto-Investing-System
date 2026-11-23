"""Independent Source legacy oracle plus repeating-ratio valuation examples."""

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
from pathlib import Path
from random import Random

import execution_fx_v1_oracle as oracle
import pytest

from app.core.migration_hash import candidate_digests
from app.domain.execution.fx import (
    DirectQuote,
    NativeAmount,
    RationalNativeAmount,
    convert_native_amounts,
    convert_native_ratios,
)
from app.domain.execution.positions import ExactAmount

AT = datetime(2026, 10, 26, tzinfo=UTC)
KW = dict(
    reporting_currency="USD",
    as_of=AT,
    known_as_of=AT + timedelta(hours=1),
    maximum_quote_age=timedelta(minutes=10),
    native_balances_complete=True,
)


def quote(currency="BTC", rate="3", **changes):
    return DirectQuote(
        **(
            dict(
                quote_id="rate-" + currency,
                source="source",
                currency=currency,
                reporting_currency="USD",
                reporting_units_per_native=Decimal(rate),
                price_at=AT,
                known_at=AT,
            )
            | changes
        )
    )


def rational(currency, n, d=1):
    return RationalNativeAmount(currency, ExactAmount.of(Fraction(n, d)))


def value(item):
    return Fraction(item.numerator, item.denominator)


def test_legacy_oracle_retains_the_exact_pre_shared_loop_source():
    """冻结 oracle 原文：按签名口径（CRLF）比对。

    断言值 a0e41cbe… 是**CRLF** 版本；仓库检出一律 LF（.gitattributes 未固定、
    core.autocrlf=false），直接对磁盘字节取哈希会误判为"原文被改"。
    规范化为签名口径后再比，内容改动仍会失败。
    """
    raw = Path(__file__).with_name("execution_fx_v1_oracle.py").read_bytes()
    assert "a0e41cbe1c27675038a230fb2199166aa8372dbc5dfcb62aede3ac65ad5bc865" in (
        candidate_digests(raw)
    )


@pytest.mark.parametrize("sign", [1, -1])
def test_repeating_inverse_value_is_not_rounded_before_foreign_exchange(sign):
    amount = rational("BTC", sign, 3)
    result = convert_native_ratios([amount], [quote()], **KW)
    assert value(result.complete_total) == sign
    assert value(result.items[0].native) == Fraction(sign, 3)
    # The original public display is 50 significant digits, not a valuation
    # input. Multiplying that rounded decimal by three does not equal one.
    assert Fraction(Decimal(amount.value.decimal)) * 3 != sign
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.traps[Inexact] = True
        assert convert_native_ratios([amount], [quote()], **KW) == result


def test_partial_subtotal_does_not_become_complete_by_omitting_a_zero_currency_quote():
    result = convert_native_ratios([rational("USD", 5, 3), rational("USDT", 0)], [], **KW)
    assert value(result.known_converted_subtotal) == Fraction(5, 3)
    assert result.complete_total is None and result.issues == ("USDT:fx_quote_missing",)
    known = convert_native_ratios(
        [rational("USD", 5, 3), rational("USDT", 0)], [quote("USDT", "0.99")], **KW
    )
    assert value(known.complete_total) == Fraction(5, 3)


@pytest.mark.parametrize(
    "kind,issue",
    [
        ("missing", "missing"),
        ("future", "after_valuation"),
        ("late", "not_yet_known"),
        ("stale", "stale"),
        ("coverage", "native_balance_coverage_incomplete"),
    ],
)
def test_missing_future_late_stale_and_incomplete_inputs_remain_unknown(kind, issue):
    quotes, args = [quote()], KW.copy()
    if kind == "missing":
        quotes = []
    elif kind == "future":
        quotes = [quote(price_at=AT + timedelta(minutes=1), known_at=AT + timedelta(minutes=2))]
    elif kind == "late":
        quotes = [quote(known_at=AT + timedelta(hours=2))]
    elif kind == "stale":
        quotes = [quote(price_at=AT - timedelta(minutes=11))]
    else:
        args["native_balances_complete"] = False
    result = convert_native_ratios([rational("BTC", 1, 3)], quotes, **args)
    assert result.complete_total is None and any(issue in item for item in result.issues)


@pytest.mark.parametrize(
    "item,error",
    [
        (ExactAmount(1, 0, "0"), "invalid"),
        (ExactAmount(True, 1, "1"), "invalid"),
        (ExactAmount(1, -1, "-1"), "invalid"),
        (ExactAmount(2, 2, "1"), "noncanonical"),
        (ExactAmount(1, 1, "2"), "noncanonical"),
        (Decimal("0.1"), "required"),
    ],
)
def test_invalid_or_rounded_ratios_cannot_enter_valuation(item, error):
    with pytest.raises(ValueError, match=error):
        RationalNativeAmount("BTC", item)


def test_duplicate_currency_or_ambiguous_rate_never_gets_silently_summed_or_selected():
    with pytest.raises(ValueError, match="duplicate_native_currency"):
        convert_native_ratios([rational("BTC", 1), rational("BTC", -1)], [quote()], **KW)
    with pytest.raises(ValueError, match="selection_ambiguous"):
        convert_native_ratios([rational("BTC", 1, 3)], [quote(), quote(rate="4")], **KW)


@pytest.mark.parametrize("seed", range(10))
def test_unchanged_decimal_inputs_match_independent_source_oracle(seed):
    rng = Random(seed)
    amounts = [
        NativeAmount(currency, Decimal(rng.randint(-1000, 1000)).scaleb(-5))
        for currency in ("USD", "USDT", "BTC")
    ]
    quotes = [quote("USDT", "0.9991"), quote("BTC", "90000.123456789")]
    expected = oracle.convert_native_amounts(
        [oracle.NativeAmount(a.currency, a.value) for a in amounts],
        [oracle.DirectQuote(**asdict(q)) for q in quotes],
        **KW,
    )
    assert asdict(convert_native_amounts(amounts, quotes, **KW)) == asdict(expected)
    derived = [RationalNativeAmount(a.currency, ExactAmount.of(Fraction(a.value))) for a in amounts]
    values = asdict(convert_native_ratios(derived, quotes, **KW))
    values["formula_version"] = expected.formula_version
    assert values == asdict(expected)


@pytest.mark.parametrize("kind", ["empty", "no_quotes", "late", "incomplete"])
def test_legacy_empty_and_partial_results_preserve_all_metadata(kind):
    amounts = [] if kind == "empty" else [NativeAmount("BTC", Decimal("0.000000000000000001"))]
    quotes = (
        []
        if kind == "no_quotes"
        else [quote(known_at=AT + timedelta(hours=2) if kind == "late" else AT)]
    )
    args = KW | dict(native_balances_complete=kind != "incomplete")
    assert asdict(convert_native_amounts(amounts, quotes, **args)) == asdict(
        oracle.convert_native_amounts(
            [oracle.NativeAmount(a.currency, a.value) for a in amounts],
            [oracle.DirectQuote(**asdict(q)) for q in quotes],
            **args,
        )
    )
