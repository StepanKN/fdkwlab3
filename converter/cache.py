"""Локальное хранилище последнего проверенного снимка курсов."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import tempfile

from converter.rates import RateSnapshot

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CURRENCY_CODE_RE = re.compile(r"^[A-Z]{3}$")
_DECIMAL_STR_RE = re.compile(r"^\d+(?:\.\d+)?$")


def default_cache_path() -> Path:
    """Возвращает путь к JSON-файлу кэша в локальном каталоге пользователя."""
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        return Path(local_appdata) / "currency_converter" / "rates_cache.json"
    return Path.home() / ".currency_converter" / "rates_cache.json"


def _validate_iso_date(raw_date: object) -> str | None:
    if not isinstance(raw_date, str):
        return None
    if not _ISO_DATE_RE.fullmatch(raw_date):
        return None
    try:
        parsed = date.fromisoformat(raw_date)
    except ValueError:
        return None
    return parsed.isoformat()


def _parse_rate_str(raw_value: object) -> Decimal | None:
    if not isinstance(raw_value, str):
        return None
    if not _DECIMAL_STR_RE.fullmatch(raw_value):
        return None
    try:
        value = Decimal(raw_value)
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0:
        return None
    return value


def _validate_snapshot_dict(data: object) -> RateSnapshot | None:
    if not isinstance(data, dict):
        return None

    iso_date = _validate_iso_date(data.get("date"))
    if iso_date is None:
        return None

    raw_source = data.get("source")
    if not isinstance(raw_source, str) or not raw_source.strip():
        return None

    raw_rates = data.get("rates")
    if not isinstance(raw_rates, dict) or len(raw_rates) < 2:
        return None

    parsed_rates: dict[str, Decimal] = {}
    for code, raw_rate in raw_rates.items():
        if not isinstance(code, str) or not _CURRENCY_CODE_RE.fullmatch(code):
            return None
        rate = _parse_rate_str(raw_rate)
        if rate is None:
            return None
        parsed_rates[code] = rate

    if parsed_rates.get("MDL") != Decimal("1"):
        return None

    return RateSnapshot(date=iso_date, source=raw_source.strip(), rates=parsed_rates)


class RateCache:
    """Атомарное чтение и запись последнего проверенного снимка курсов в JSON."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_cache_path()

    def load(self) -> RateSnapshot | None:
        """Читает и повторно валидирует кэш; при любой ошибке возвращает None."""
        try:
            raw_text = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError:
            return None

        return _validate_snapshot_dict(data)

    def save(self, snapshot: RateSnapshot) -> Path:
        """Валидирует снимок и атомарно записывает его на диск."""
        payload = {
            "date": snapshot.date,
            "source": snapshot.source,
            "rates": {code: format(rate, "f") for code, rate in snapshot.rates.items()},
        }
        if _validate_snapshot_dict(payload) is None:
            raise ValueError("Невозможно сохранить некорректный снимок курсов в кэш.")

        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=".rates_cache_",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                json.dump(payload, tmp_file, ensure_ascii=False, indent=2)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, self.path)
        except Exception:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise
        return self.path
