"""Валидация суммы и десятичная конвертация валют."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

from converter.rates import RateSnapshot

_AMOUNT_RE = re.compile(r"^-?\d+(?:[.,]\d+)?$")


class ValidationError(ValueError):
    """Ошибка входных данных для конвертации."""


@dataclass(frozen=True)
class ConversionResult:
    """Результат конвертации с датой снимка и источником."""

    amount: Decimal
    from_code: str
    to_code: str
    date: str
    source: str


def parse_positive_amount(raw_amount: str) -> Decimal:
    """Проверяет и преобразует строковую сумму в конечное положительное Decimal."""
    if not isinstance(raw_amount, str):
        raise ValidationError("Сумма должна быть строкой.")

    cleaned = raw_amount.strip()
    if not cleaned:
        raise ValidationError("Введите сумму для конвертации.")

    if not _AMOUNT_RE.fullmatch(cleaned):
        raise ValidationError(
            "Некорректная сумма. Используйте положительное число с точкой или запятой."
        )

    normalized = cleaned.replace(",", ".")
    try:
        value = Decimal(normalized)
    except InvalidOperation as exc:
        raise ValidationError("Не удалось распознать числовое значение суммы.") from exc

    if not value.is_finite() or value <= 0:
        raise ValidationError("Сумма должна быть больше нуля.")

    return value


def convert_amount(
    raw_amount: str | Decimal,
    from_code: str,
    to_code: str,
    snapshot: RateSnapshot,
) -> ConversionResult:
    """Выполняет десятичный пересчёт по одному проверенному снимку курсов."""
    if isinstance(raw_amount, Decimal):
        if not raw_amount.is_finite() or raw_amount <= 0:
            raise ValidationError("Сумма должна быть конечной и больше нуля.")
        amount = raw_amount
    else:
        amount = parse_positive_amount(raw_amount)

    if not from_code or not to_code:
        raise ValidationError("Выберите исходную и целевую валюты.")
    if from_code not in snapshot.rates or to_code not in snapshot.rates:
        raise ValidationError("Выбранная валюта отсутствует в текущем снимке курсов.")

    if from_code == to_code:
        converted = amount
    else:
        converted = amount * snapshot.rates[from_code] / snapshot.rates[to_code]

    return ConversionResult(
        amount=converted,
        from_code=from_code,
        to_code=to_code,
        date=snapshot.date,
        source=snapshot.source,
    )


def format_converted_amount(value: Decimal, *, same_currency: bool = False) -> str:
    """Форматирует итоговую сумму для отображения, выполняя округление только при выводе."""
    if same_currency:
        return format(value, "f")

    if value >= Decimal("0.01"):
        rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return format(rounded, "f")

    rounded = value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    if rounded == 0:
        rounded = value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    return format(rounded, "f")
