"""Currency Registry, Localization Pack Seeding & Deterministic Quantization Helper (Stage 1 CP1).

Rounding Semantics (Stage 0 DEC-04 & Stage 1 Plan §12):
- Internal calculations MUST remain in full Python `Decimal` precision (no binary `float`).
- Quantization is applied strictly at explicit financial boundaries (capitalization,
  depreciation posting, disposal gain/loss) using the currency's ISO-4217
  `minor_unit_scale` from `currency_registry` and its configured `rounding_mode`
  (`ROUND_HALF_UP`).
- Supports 0-decimal (JPY, KRW), 2-decimal (INR, USD, AED, SAR, EUR, GBP), and
  3-decimal (BHD, KWD, OMR) currencies without assuming 2 decimal places.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CurrencyRegistry, LocalizationPack

_ROUNDING_MODES: dict[str, str] = {
    'ROUND_HALF_UP': ROUND_HALF_UP,
}

INITIAL_CURRENCIES: tuple[dict[str, Any], ...] = (
    {'code': 'INR', 'name': 'Indian Rupee', 'minor_unit_scale': 2, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'USD', 'name': 'US Dollar', 'minor_unit_scale': 2, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'AED', 'name': 'UAE Dirham', 'minor_unit_scale': 2, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'SAR', 'name': 'Saudi Riyal', 'minor_unit_scale': 2, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'EUR', 'name': 'Euro', 'minor_unit_scale': 2, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'GBP', 'name': 'British Pound Sterling', 'minor_unit_scale': 2, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'BHD', 'name': 'Bahraini Dinar', 'minor_unit_scale': 3, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'KWD', 'name': 'Kuwaiti Dinar', 'minor_unit_scale': 3, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'OMR', 'name': 'Omani Rial', 'minor_unit_scale': 3, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'JPY', 'name': 'Japanese Yen', 'minor_unit_scale': 0, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'KRW', 'name': 'South Korean Won', 'minor_unit_scale': 0, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
)

INITIAL_LOCALIZATION_PACKS: tuple[dict[str, Any], ...] = (
    {
        'code': 'IN-v1',
        'version': '1.0',
        'country_code': 'IN',
        'name': 'India Localization Pack v1',
        'default_currency': 'INR',
        'default_fy_start_month': 4,
        'default_accounting_framework': 'INDIAN_AS',
        'default_proration_mode': 'full_month',
        'default_residual_percent': Decimal('5.00'),
        'is_active': True,
    },
    {
        'code': 'GLOBAL-v1',
        'version': '1.0',
        'country_code': None,
        'name': 'Global Baseline Localization Pack v1',
        'default_currency': 'USD',
        'default_fy_start_month': 1,
        'default_accounting_framework': 'IFRS',
        'default_proration_mode': 'full_month',
        'default_residual_percent': Decimal('0.00'),
        'is_active': True,
    },
)


def seed_currency_and_localization_defaults(db: Session, *, commit: bool = True) -> None:
    """Idempotently seed ISO-4217 currencies and baseline localization packs."""
    existing_currencies = {
        row.code: row for row in db.scalars(select(CurrencyRegistry)).all()
    }
    for spec in INITIAL_CURRENCIES:
        if spec['code'] not in existing_currencies:
            db.add(CurrencyRegistry(**spec))
    db.flush()

    existing_packs = {
        row.code: row for row in db.scalars(select(LocalizationPack)).all()
    }
    for spec in INITIAL_LOCALIZATION_PACKS:
        if spec['code'] not in existing_packs:
            db.add(LocalizationPack(**spec))

    if commit:
        db.commit()
    else:
        db.flush()


def _coerce_decimal_strict(value: Any) -> Decimal:
    """Strictly parse a monetary value into a finite Decimal, rejecting floats and booleans."""
    if isinstance(value, bool):
        raise ValueError('Boolean values are not valid monetary amounts')
    if isinstance(value, float):
        raise ValueError('Binary float values are not permitted for monetary amounts; use Decimal or str')
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError('Blank string is not a valid monetary amount')
        try:
            dec = Decimal(stripped)
        except InvalidOperation as exc:
            raise ValueError(f'Invalid decimal string: {value!r}') from exc
    else:
        raise ValueError(f'Unsupported monetary input type: {type(value).__name__}')

    if not dec.is_finite():
        raise ValueError(f'Non-finite monetary value is not permitted: {value!r}')
    return dec


def get_active_currency(db: Session, currency_code: str) -> CurrencyRegistry:
    """Fetch an active ISO-4217 currency from currency_registry or raise ValueError."""
    if not isinstance(currency_code, str) or len(currency_code.strip()) != 3:
        raise ValueError(f'Invalid ISO-4217 currency code: {currency_code!r}')
    normalized = currency_code.strip().upper()
    row = db.scalar(
        select(CurrencyRegistry).where(CurrencyRegistry.code == normalized)
    )
    if row is None:
        raise ValueError(f'Unknown currency code: {normalized}')
    if not row.is_active:
        raise ValueError(f'Currency {normalized} is inactive')
    return row


def quantize_with_scale(
    amount: Decimal | int | str,
    minor_unit_scale: int,
    rounding_mode: str = 'ROUND_HALF_UP',
    *,
    allow_negative: bool = True,
) -> Decimal:
    """Quantize a finite Decimal/int/str amount to the specified minor-unit scale."""
    if isinstance(minor_unit_scale, bool) or not isinstance(minor_unit_scale, int) or not (0 <= minor_unit_scale <= 4):
        raise ValueError(f'minor_unit_scale must be an integer between 0 and 4, got {minor_unit_scale!r}')
    if rounding_mode not in _ROUNDING_MODES:
        raise ValueError(f'Unsupported rounding_mode: {rounding_mode!r}')

    dec = _coerce_decimal_strict(amount)
    if not allow_negative and dec < Decimal('0'):
        raise ValueError(f'Negative monetary amount is not permitted: {dec}')

    quantum = Decimal(1) if minor_unit_scale == 0 else Decimal(10) ** (-minor_unit_scale)
    try:
        quantized = dec.quantize(quantum, rounding=_ROUNDING_MODES[rounding_mode])
    except InvalidOperation as exc:
        raise ValueError(f'Monetary amount exceeds representable Decimal precision: {amount!r}') from exc
    # Normalize negative zero (-0.00 -> 0.00)
    if quantized == 0:
        quantized = Decimal(0).quantize(quantum)
    return quantized


def quantize_currency_amount(
    db: Session,
    amount: Decimal | int | str,
    currency_code: str,
    *,
    allow_negative: bool = True,
) -> Decimal:
    """Quantize a monetary amount using currency_registry minor-unit scale and rounding policy."""
    currency = get_active_currency(db, currency_code)
    return quantize_with_scale(
        amount,
        currency.minor_unit_scale,
        currency.rounding_mode,
        allow_negative=allow_negative,
    )
