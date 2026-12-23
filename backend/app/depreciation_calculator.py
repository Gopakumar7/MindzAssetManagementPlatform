"""Pure, Stateless Fixed Asset Depreciation Calculation Engine (Stage 2A — S2-CP1).

Implements accepted Stage 2A accounting policy rules:
- AD-02: Strict Python Decimal arithmetic (zero float), ISO-4217 minor_unit_scale (0, 2, 3) ROUND_HALF_UP.
- AD-04: WDV based on FY-opening NBV * annual_rate, apportioned across FY periods with FY-end true-up.
- AD-05: Actual FY calendar-day denominator (365 non-leap / 366 leap).
- AD-06: Fixed-precision SL periodic amounts + final-period plug.
- AD-07: Terminal convergence to residual value + configurable implied-rate coherence warning (2.00 pp)
         and non-blocking day-normalized terminal review flag (2.0x).
- AD-08: Commencement on available_for_use_date (inclusive under pro_rata_daily); idle assets continue.
- AD-09: Disposal/HFS cutoff pro-rata calculation honoring disposal_day_convention ('inclusive'/'exclusive').
- AD-12: Same-FY closed-period catch-up computation preserving the same FY-opening WDV base.
- AD-16: Prospective WDV annual rate revision coherence check.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any


ZERO = Decimal('0')
HUNDRED = Decimal('100')


def quantize_amount(value: Decimal, scale: int) -> Decimal:
    """Quantize a Decimal amount to ISO-4217 minor_unit_scale using ROUND_HALF_UP."""
    if not isinstance(value, Decimal):
        raise TypeError('Monetary amount must be a Decimal')
    if scale < 0 or scale > 4:
        raise ValueError(f'Unsupported currency scale: {scale}')
    quantum = Decimal('1') if scale == 0 else Decimal('1').scaleb(-scale)
    return value.quantize(quantum, rounding=ROUND_HALF_UP)


def add_months(start: date, months: int) -> date:
    """Add calendar months to a date, clamping day to the target month's last day."""
    total_months = (start.year * 12 + (start.month - 1)) + months
    year = total_months // 12
    month = (total_months % 12) + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(start.day, last_day))


def end_of_useful_life_date(start_date: date, useful_life_months: int) -> date:
    """Return the inclusive last active day of an asset's useful life."""
    return add_months(start_date, useful_life_months) - timedelta(days=1)


def fiscal_year_bounds(target_date: date, fy_start_month: int) -> tuple[date, date]:
    """Return (fy_start_date, fy_end_date) for the fiscal year containing target_date."""
    if target_date.month >= fy_start_month:
        fy_start = date(target_date.year, fy_start_month, 1)
    else:
        fy_start = date(target_date.year - 1, fy_start_month, 1)
    fy_end = add_months(fy_start, 12) - timedelta(days=1)
    return fy_start, fy_end


def fy_calendar_days(target_date: date, fy_start_month: int) -> int:
    """Actual calendar days in the fiscal year containing target_date (365 or 366, AD-05)."""
    fy_start, fy_end = fiscal_year_bounds(target_date, fy_start_month)
    return (fy_end - fy_start).days + 1


def compute_implied_wdv_rate_percent(
    opening_basis: Decimal,
    residual_value: Decimal,
    remaining_useful_life_months: int,
) -> Decimal | None:
    """Compute implied annual WDV rate percentage: (1 - (R/C)^(1/n)) * 100.

    Returns None when residual_value <= 0 or opening_basis <= 0 or remaining_useful_life_months <= 0
    (skipping coherence warning when residual == 0 per AD-07).
    """
    if residual_value <= ZERO or opening_basis <= ZERO or remaining_useful_life_months <= 0:
        return None
    if residual_value >= opening_basis:
        return ZERO
    years = Decimal(remaining_useful_life_months) / Decimal(12)
    if years <= ZERO:
        return None
    ratio = residual_value / opening_basis
    # Use high-precision Decimal ln/exp to avoid binary float arithmetic
    # (R/C)^(1/years) = exp(ln(R/C) / years)
    power = (ratio.ln() / years).exp()
    implied_pct = (Decimal('1') - power) * HUNDRED
    return implied_pct.quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)


def check_wdv_rate_coherence(
    configured_rate_pct: Decimal,
    opening_basis: Decimal,
    residual_value: Decimal,
    remaining_useful_life_months: int,
    warning_threshold_pp: Decimal = Decimal('2.00'),
) -> dict[str, Any]:
    """Evaluate AD-07 / AD-16 implied-rate divergence warning (non-blocking product control)."""
    implied_pct = compute_implied_wdv_rate_percent(opening_basis, residual_value, remaining_useful_life_months)
    if implied_pct is None:
        return {
            'warning': False,
            'implied_rate_pct': None,
            'configured_rate_pct': str(configured_rate_pct),
            'divergence_pp': None,
            'threshold_pp': str(warning_threshold_pp),
        }
    divergence = abs(configured_rate_pct - implied_pct).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    return {
        'warning': divergence > warning_threshold_pp,
        'implied_rate_pct': str(implied_pct),
        'configured_rate_pct': str(configured_rate_pct),
        'divergence_pp': str(divergence),
        'threshold_pp': str(warning_threshold_pp),
    }


@dataclass(frozen=True)
class PeriodSpec:
    period: str
    start_date: date
    end_date: date
    period_type: str = 'monthly'
    fiscal_year_label: str = ''
    is_fy_final_period: bool = False


@dataclass(frozen=True)
class PeriodCalculationResult:
    period: str
    depreciation_amount: Decimal
    opening_book_value: Decimal
    accumulated_depreciation_after: Decimal
    closing_book_value: Decimal
    active_days: int
    denominator_days: int
    is_terminal_period: bool
    terminal_true_up_review_required: bool
    calculation_snapshot: dict[str, Any] = field(default_factory=dict)


def active_days_in_period(
    period_start: date,
    period_end: date,
    available_for_use_date: date,
    life_end_date: date,
    cutoff_date: date | None = None,
    disposal_day_convention: str = 'inclusive',
) -> int:
    """Compute inclusive active days within [period_start, period_end] for pro_rata_daily."""
    effective_start = max(period_start, available_for_use_date)
    effective_end = min(period_end, life_end_date)
    if cutoff_date is not None:
        effective_cutoff = cutoff_date if disposal_day_convention == 'inclusive' else (cutoff_date - timedelta(days=1))
        effective_end = min(effective_end, effective_cutoff)
    if effective_end < effective_start:
        return 0
    return (effective_end - effective_start).days + 1


def calculate_period_depreciation(
    *,
    method: str,
    proration_mode: str,
    currency_code: str,
    currency_scale: int,
    capitalised_cost: Decimal,
    residual_value: Decimal,
    useful_life_months: int,
    available_for_use_date: date,
    accumulated_depreciation: Decimal,
    period_spec: PeriodSpec,
    fy_start_month: int,
    wdv_annual_rate: Decimal | None = None,
    fy_opening_nbv: Decimal | None = None,
    fy_accumulated_so_far: Decimal = ZERO,
    fy_active_days_so_far: int = 0,
    fy_active_months_so_far: int | None = None,
    posted_months_count: int = 0,
    remaining_months_override: int | None = None,
    fixed_sl_period_rate: Decimal | None = None,
    prospective_revision: bool = False,
    prior_period_charge: Decimal | None = None,
    prior_period_active_days: int | None = None,
    wdv_terminal_review_multiplier: Decimal = Decimal('2.00'),
    cutoff_date: date | None = None,
    disposal_day_convention: str = 'inclusive',
) -> PeriodCalculationResult:
    """Pure, deterministic calculation of one period's depreciation charge."""
    opening_nbv = capitalised_cost - accumulated_depreciation
    remaining_depreciable = opening_nbv - residual_value
    life_end = end_of_useful_life_date(available_for_use_date, useful_life_months)
    total_life_days = (life_end - available_for_use_date).days + 1
    fy_days = fy_calendar_days(period_spec.start_date, fy_start_month)

    if remaining_depreciable <= ZERO:
        zero_q = quantize_amount(ZERO, currency_scale)
        return PeriodCalculationResult(
            period=period_spec.period,
            depreciation_amount=zero_q,
            opening_book_value=opening_nbv,
            accumulated_depreciation_after=accumulated_depreciation,
            closing_book_value=opening_nbv,
            active_days=0,
            denominator_days=fy_days if proration_mode == 'pro_rata_daily' else 12,
            is_terminal_period=False,
            terminal_true_up_review_required=False,
            calculation_snapshot={'reason': 'fully_depreciated', 'method': method, 'currency': currency_code, 'scale': currency_scale},
        )

    if proration_mode == 'pro_rata_daily':
        act_days = active_days_in_period(
            period_spec.start_date,
            period_spec.end_date,
            available_for_use_date,
            life_end,
            cutoff_date=cutoff_date,
            disposal_day_convention=disposal_day_convention,
        )
        if act_days <= 0:
            zero_q = quantize_amount(ZERO, currency_scale)
            return PeriodCalculationResult(
                period=period_spec.period,
                depreciation_amount=zero_q,
                opening_book_value=opening_nbv,
                accumulated_depreciation_after=accumulated_depreciation,
                closing_book_value=opening_nbv,
                active_days=0,
                denominator_days=fy_days,
                is_terminal_period=False,
                terminal_true_up_review_required=False,
                calculation_snapshot={'reason': 'zero_active_days', 'method': method, 'currency': currency_code, 'scale': currency_scale},
            )
        is_terminal = cutoff_date is None and period_spec.end_date >= life_end
    else:
        # full_month convention
        if period_spec.end_date < available_for_use_date:
            zero_q = quantize_amount(ZERO, currency_scale)
            return PeriodCalculationResult(
                period=period_spec.period,
                depreciation_amount=zero_q,
                opening_book_value=opening_nbv,
                accumulated_depreciation_after=accumulated_depreciation,
                closing_book_value=opening_nbv,
                active_days=0,
                denominator_days=12,
                is_terminal_period=False,
                terminal_true_up_review_required=False,
                calculation_snapshot={'reason': 'before_available_for_use', 'method': method, 'currency': currency_code, 'scale': currency_scale},
            )
        act_days = (period_spec.end_date - period_spec.start_date).days + 1
        rem_months = (
            remaining_months_override
            if remaining_months_override is not None
            else max(1, useful_life_months - posted_months_count)
        )
        is_terminal = cutoff_date is None and rem_months <= 1

    raw_amount: Decimal
    denom_days: int
    effective_fy_open = fy_opening_nbv if fy_opening_nbv is not None else opening_nbv

    if method == 'straight_line':
        if proration_mode == 'pro_rata_daily':
            denom_days = total_life_days
            if is_terminal:
                raw_amount = remaining_depreciable
            else:
                depreciable_base = capitalised_cost - residual_value
                eff_period_start = max(period_spec.start_date, available_for_use_date)
                elapsed_days = max(0, (eff_period_start - available_for_use_date).days)
                expected_unrevised_accum = (
                    quantize_amount(depreciable_base * Decimal(elapsed_days) / Decimal(total_life_days), currency_scale)
                    if elapsed_days > 0
                    else ZERO
                )
                # REV-MED-04: Spread remaining depreciable base over remaining life when prospectively revised
                if elapsed_days > 0 and (
                    prospective_revision
                    or abs(accumulated_depreciation - expected_unrevised_accum) > Decimal('1.00')
                ):
                    remaining_life_days = max(1, (life_end - eff_period_start).days + 1)
                    denom_days = remaining_life_days
                    raw_amount = quantize_amount(
                        remaining_depreciable * Decimal(act_days) / Decimal(remaining_life_days),
                        currency_scale,
                    )
                else:
                    raw_amount = quantize_amount(
                        depreciable_base * Decimal(act_days) / Decimal(total_life_days),
                        currency_scale,
                    )
        else:
            denom_days = 12
            if is_terminal:
                raw_amount = remaining_depreciable
            elif fixed_sl_period_rate is not None:
                raw_amount = quantize_amount(fixed_sl_period_rate, currency_scale)
            else:
                rem_months = (
                    remaining_months_override
                    if remaining_months_override is not None
                    else max(1, useful_life_months - posted_months_count)
                )
                unrevised_rate = quantize_amount(
                    (capitalised_cost - residual_value) / Decimal(useful_life_months),
                    currency_scale,
                )
                quantum = Decimal('1') if currency_scale == 0 else Decimal('1').scaleb(-currency_scale)
                # REV-MED-04: Spread remaining depreciable base over remaining months when prospectively revised
                if posted_months_count > 0 and (
                    prospective_revision
                    or abs(accumulated_depreciation - (unrevised_rate * Decimal(posted_months_count)))
                    > (quantum * Decimal(posted_months_count))
                ):
                    raw_amount = quantize_amount(
                        remaining_depreciable / Decimal(rem_months),
                        currency_scale,
                    )
                else:
                    raw_amount = unrevised_rate
    elif method == 'wdv':
        if wdv_annual_rate is None or wdv_annual_rate <= ZERO or wdv_annual_rate > HUNDRED:
            raise ValueError('wdv_annual_rate must be in (0, 100] for WDV method')
        rate_dec = wdv_annual_rate / HUNDRED
        annual_wdv_full = effective_fy_open * rate_dec

        if proration_mode == 'pro_rata_daily':
            denom_days = fy_days
            if is_terminal:
                raw_amount = remaining_depreciable
            elif period_spec.is_fy_final_period and cutoff_date is None:
                # AD-04 Opt A FY-end rounding true-up
                total_fy_active = fy_active_days_so_far + act_days
                fy_target = quantize_amount(
                    annual_wdv_full * Decimal(total_fy_active) / Decimal(fy_days),
                    currency_scale,
                )
                raw_amount = fy_target - fy_accumulated_so_far
                if raw_amount < ZERO:
                    raw_amount = ZERO
            else:
                raw_amount = quantize_amount(
                    annual_wdv_full * Decimal(act_days) / Decimal(fy_days),
                    currency_scale,
                )
        else:
            denom_days = 12
            if is_terminal:
                raw_amount = remaining_depreciable
            elif period_spec.is_fy_final_period and cutoff_date is None:
                # REV-CRIT-01: Prorate FY-end WDV true-up by actual eligible active months in the FY
                if fy_active_months_so_far is not None:
                    total_fy_months = max(1, min(12, fy_active_months_so_far + 1))
                else:
                    fy_start_d, fy_end_d = fiscal_year_bounds(period_spec.start_date, fy_start_month)
                    if available_for_use_date <= fy_start_d:
                        total_fy_months = 12
                    else:
                        eff_months = (
                            (fy_end_d.year - available_for_use_date.year) * 12
                            + (fy_end_d.month - available_for_use_date.month)
                            + 1
                        )
                        total_fy_months = max(1, min(12, eff_months))
                fy_target = quantize_amount(
                    annual_wdv_full * Decimal(total_fy_months) / Decimal(12),
                    currency_scale,
                )
                raw_amount = fy_target - fy_accumulated_so_far
                if raw_amount < ZERO:
                    raw_amount = ZERO
            else:
                raw_amount = quantize_amount(annual_wdv_full / Decimal(12), currency_scale)
    else:
        raise ValueError(f'Unsupported depreciation method: {method}')

    # Residual floor clamp (never breach residual_value)
    charge = min(quantize_amount(raw_amount, currency_scale), quantize_amount(remaining_depreciable, currency_scale))
    if charge < ZERO:
        charge = quantize_amount(ZERO, currency_scale)

    accum_after = accumulated_depreciation + charge
    close_nbv = capitalised_cost - accum_after

    # AD-07: Non-blocking day-normalized terminal review flag (> multiplier * prior normalized charge)
    terminal_review = False
    ratio_str: str | None = None
    if method == 'wdv' and is_terminal and prior_period_charge is not None and prior_period_charge > ZERO:
        if proration_mode == 'pro_rata_daily' and prior_period_active_days and prior_period_active_days > 0 and act_days > 0:
            prior_daily = prior_period_charge / Decimal(prior_period_active_days)
            curr_daily = charge / Decimal(act_days)
            ratio = curr_daily / prior_daily
        else:
            ratio = charge / prior_period_charge
        ratio_q = ratio.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        ratio_str = str(ratio_q)
        if ratio > wdv_terminal_review_multiplier:
            terminal_review = True

    snapshot: dict[str, Any] = {
        'method': method,
        'proration_mode': proration_mode,
        'currency': currency_code,
        'scale': currency_scale,
        'capitalised_cost': str(capitalised_cost),
        'residual_value': str(residual_value),
        'useful_life_months': useful_life_months,
        'available_for_use_date': available_for_use_date.isoformat(),
        'opening_nbv': str(opening_nbv),
        'fy_opening_nbv': str(effective_fy_open) if method == 'wdv' else None,
        'wdv_annual_rate': str(wdv_annual_rate) if wdv_annual_rate is not None else None,
        'active_days': act_days,
        'denominator_days': denom_days,
        'is_terminal_period': is_terminal,
        'terminal_ratio': ratio_str,
        'terminal_true_up_review_required': terminal_review,
        'depreciation_amount': str(charge),
        'accumulated_depreciation_after': str(accum_after),
        'closing_book_value': str(close_nbv),
    }

    return PeriodCalculationResult(
        period=period_spec.period,
        depreciation_amount=charge,
        opening_book_value=opening_nbv,
        accumulated_depreciation_after=accum_after,
        closing_book_value=close_nbv,
        active_days=act_days,
        denominator_days=denom_days,
        is_terminal_period=is_terminal,
        terminal_true_up_review_required=terminal_review,
        calculation_snapshot=snapshot,
    )
