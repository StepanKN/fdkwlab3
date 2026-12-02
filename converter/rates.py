"""Загрузка, разбор и валидация официальных курсов НБМ."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import re
import socket
import time
from typing import Callable
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

BNM_SOURCE = "Национальный банк Молдовы"
BNM_URL_TEMPLATE = "https://www.bnm.md/en/official_exchange_rates?get_xml=1&date={date_str}"
CHISINAU_TZ_NAME = "Europe/Chisinau"

DEFAULT_REQUEST_TIMEOUT = 5.0
DEFAULT_TOTAL_TIMEOUT = 15.0
DEFAULT_MAX_DAYS_BACK = 7

_BNM_DATE_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
_CURRENCY_CODE_RE = re.compile(r"^[A-Z]{3}$")
_DECIMAL_TEXT_RE = re.compile(r"^\d+(?:\.\d+)?$")


class RatesError(Exception):
    """Базовая ошибка загрузки или разбора курсов."""


class NoPublicationError(RatesError):
    """Источник вернул корректный, но пустой набор курсов на дату."""


class InvalidRatesResponseError(RatesError):
    """Ответ источника повреждён или не прошёл валидацию."""


class RatesTransportError(RatesError):
    """Сетевой сбой, ошибка HTTP или превышение таймаута."""


class NoPublicationsInRangeError(RatesError):
    """В допустимом диапазоне дат не найдено ни одной публикации."""


@dataclass(frozen=True)
class RateSnapshot:
    """Проверенный снимок курсов валют к MDL за одну дату."""

    date: str
    source: str
    rates: dict[str, Decimal]


@dataclass(frozen=True)
class RatesLoadResult:
    """Результат успешной загрузки курсов из источника."""

    snapshot: RateSnapshot
    requested_date: str
    is_previous_publication: bool


def get_chisinau_today(now: datetime | None = None) -> date:
    """Возвращает текущую календарную дату в часовом поясе Europe/Chisinau."""
    try:
        tz = ZoneInfo(CHISINAU_TZ_NAME)
    except ZoneInfoNotFoundError as exc:
        raise RatesError(
            "Не найдена база часовых поясов для Europe/Chisinau. "
            "Установите пакет tzdata: python -m pip install tzdata."
        ) from exc

    if now is None:
        return datetime.now(tz).date()
    if now.tzinfo is None:
        return now.replace(tzinfo=tz).date()
    return now.astimezone(tz).date()


def build_bnm_url(target_date: date) -> str:
    """Формирует URL запроса XML официальных курсов НБМ на указанную дату."""
    return BNM_URL_TEMPLATE.format(date_str=target_date.strftime("%d.%m.%Y"))


def _parse_bnm_date(raw_date: str | None) -> str:
    if not raw_date:
        raise InvalidRatesResponseError("В ответе отсутствует дата набора курсов.")
    cleaned = raw_date.strip()
    if not _BNM_DATE_RE.fullmatch(cleaned):
        raise InvalidRatesResponseError(f"Некорректный формат даты источника: {cleaned!r}.")
    try:
        parsed = datetime.strptime(cleaned, "%d.%m.%Y").date()
    except ValueError as exc:
        raise InvalidRatesResponseError(f"Несуществующая дата источника: {cleaned!r}.") from exc
    return parsed.isoformat()


def _parse_positive_decimal(raw_text: str | None, field_name: str) -> Decimal:
    if raw_text is None:
        raise InvalidRatesResponseError(f"Отсутствует обязательное поле {field_name}.")
    cleaned = raw_text.strip()
    if not _DECIMAL_TEXT_RE.fullmatch(cleaned):
        raise InvalidRatesResponseError(
            f"Некорректное числовое значение в поле {field_name}: {cleaned!r}."
        )
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise InvalidRatesResponseError(
            f"Не удалось разобрать число в поле {field_name}: {cleaned!r}."
        ) from exc
    if not value.is_finite() or value <= 0:
        raise InvalidRatesResponseError(
            f"Поле {field_name} должно быть конечным и больше нуля."
        )
    return value


def parse_bnm_xml(payload: bytes | str, source: str = BNM_SOURCE) -> RateSnapshot:
    """Разбирает и валидирует XML НБМ, нормализуя курсы к одной единице валюты."""
    if isinstance(payload, bytes):
        if not payload.strip():
            raise InvalidRatesResponseError("Получен пустой ответ от источника.")
    elif isinstance(payload, str):
        if not payload.strip():
            raise InvalidRatesResponseError("Получен пустой ответ от источника.")
    else:
        raise InvalidRatesResponseError("Неподдерживаемый тип ответа источника.")

    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise InvalidRatesResponseError("Ответ источника не является корректным XML.") from exc

    if root.tag != "ValCurs":
        raise InvalidRatesResponseError(f"Неожиданный корневой элемент XML: {root.tag!r}.")

    iso_date = _parse_bnm_date(root.attrib.get("Date"))

    children = list(root)
    for child in children:
        if child.tag != "Valute":
            raise InvalidRatesResponseError(f"Неожиданный дочерний элемент XML: {child.tag!r}.")

    if not children:
        raise NoPublicationError(f"На дату {iso_date} публикация курсов отсутствует.")

    rates: dict[str, Decimal] = {}
    for valute in children:
        raw_code = valute.findtext("CharCode")
        if raw_code is None:
            raise InvalidRatesResponseError("В записи валюты отсутствует тег CharCode.")
        code = raw_code.strip()
        if not _CURRENCY_CODE_RE.fullmatch(code):
            raise InvalidRatesResponseError(f"Некорректный код валюты: {code!r}.")
        if code == "MDL" or code in rates:
            raise InvalidRatesResponseError(f"Дублирующийся или зарезервированный код валюты: {code}.")

        nominal = _parse_positive_decimal(valute.findtext("Nominal"), "Nominal")
        value = _parse_positive_decimal(valute.findtext("Value"), "Value")
        normalized = value / nominal
        if not normalized.is_finite() or normalized <= 0:
            raise InvalidRatesResponseError(f"Некорректный нормализованный курс для {code}.")

        rates[code] = normalized

    rates["MDL"] = Decimal("1")
    return RateSnapshot(date=iso_date, source=source, rates=rates)


def default_fetcher(url: str, timeout: float) -> bytes:
    """Выполняет HTTP GET запрос к источнику курсов с заданным таймаутом."""
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "CurrencyConverter/1.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def load_latest_rates(
    today: date | None = None,
    *,
    fetcher: Callable[[str, float], bytes | str] = default_fetcher,
    max_days_back: int = DEFAULT_MAX_DAYS_BACK,
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
    total_timeout: float = DEFAULT_TOTAL_TIMEOUT,
    source: str = BNM_SOURCE,
) -> RatesLoadResult:
    """Загружает курсы на текущую дату Кишинёва или ближайшую предыдущую публикацию."""
    if max_days_back < 0:
        raise ValueError("max_days_back должен быть неотрицательным.")
    if request_timeout <= 0 or total_timeout <= 0:
        raise ValueError("Таймауты должны быть положительными.")

    target_today = today if today is not None else get_chisinau_today()
    deadline = time.monotonic() + total_timeout

    for offset in range(max_days_back + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RatesTransportError("Превышен общий лимит времени ожидания ответа от источника.")

        attempt_timeout = min(request_timeout, remaining)
        query_date = target_today - timedelta(days=offset)
        url = build_bnm_url(query_date)

        try:
            payload = fetcher(url, attempt_timeout)
        except (TimeoutError, socket.timeout) as exc:
            raise RatesTransportError(
                f"Превышен таймаут ожидания ответа от НБМ ({query_date.isoformat()})."
            ) from exc
        except urllib.error.HTTPError as exc:
            # НБМ может отвечать пустым HTTP 404 при отсутствии публикации.
            with exc:
                if exc.code == 404:
                    try:
                        if not exc.read(1):
                            continue
                    except OSError as read_error:
                        raise RatesTransportError("Не удалось прочитать ответ НБМ.") from read_error
            raise RatesTransportError(f"Ошибка HTTP {exc.code} при обращении к НБМ.") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise RatesTransportError(f"Сетевая ошибка при обращении к НБМ: {exc}") from exc

        try:
            snapshot = parse_bnm_xml(payload, source=source)
        except NoPublicationError:
            continue

        is_previous = offset > 0 or snapshot.date != target_today.isoformat()
        return RatesLoadResult(
            snapshot=snapshot,
            requested_date=target_today.isoformat(),
            is_previous_publication=is_previous,
        )

    raise NoPublicationsInRangeError(
        f"Публикации курсов НБМ не найдены за {max_days_back + 1} дн. (до {target_today.isoformat()})."
    )
