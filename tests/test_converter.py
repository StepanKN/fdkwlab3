from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

from converter.cache import RateCache
from converter.conversion import ValidationError, convert_amount, parse_positive_amount
from converter.rates import (
    BNM_SOURCE,
    InvalidRatesResponseError,
    NoPublicationError,
    NoPublicationsInRangeError,
    RatesTransportError,
    build_bnm_url,
    load_latest_rates,
    parse_bnm_xml,
)


XML = b"""<ValCurs Date="01.12.2026">
<Valute><CharCode>EUR</CharCode><Nominal>1</Nominal><Value>20</Value></Valute>
<Valute><CharCode>JPY</CharCode><Nominal>100</Nominal><Value>10</Value></Valute>
</ValCurs>"""
EMPTY = b'<ValCurs Date="02.12.2026"/>'
TODAY = date(2026, 12, 2)
PREVIOUS = date(2026, 12, 1)


class RatesTests(unittest.TestCase):
    def test_parser_normalizes_nominal_and_includes_mdl(self):
        snapshot = parse_bnm_xml(XML)
        self.assertEqual(snapshot.date, "2026-12-01")
        self.assertEqual(snapshot.source, BNM_SOURCE)
        self.assertEqual(snapshot.rates, {"EUR": Decimal("20"), "JPY": Decimal("0.1"), "MDL": Decimal("1")})

    def test_parser_distinguishes_empty_publication_from_invalid_data(self):
        with self.assertRaises(NoPublicationError):
            parse_bnm_xml(EMPTY)
        for invalid in (b"", b"<ValCurs", b"<html/>", XML.replace(b"<Nominal>100", b"<Nominal>0")):
            with self.subTest(invalid=invalid), self.assertRaises(InvalidRatesResponseError):
                parse_bnm_xml(invalid)

    def test_searches_previous_day_on_empty_publication(self):
        no_publication = HTTPError(build_bnm_url(TODAY), 404, "Not Found", {}, BytesIO(b""))
        for first_response in (EMPTY, no_publication):
            with self.subTest(first_response=first_response):
                fetcher = Mock(side_effect=[first_response, XML])
                result = load_latest_rates(TODAY, fetcher=fetcher)
                self.assertTrue(result.is_previous_publication)
                self.assertEqual(result.snapshot.date, PREVIOUS.isoformat())
                self.assertEqual(
                    [call.args[0] for call in fetcher.call_args_list],
                    [build_bnm_url(TODAY), build_bnm_url(PREVIOUS)],
                )

    def test_stops_on_malformed_response_or_transport_failure(self):
        cases = [
            (b"<html/>", InvalidRatesResponseError),
            (URLError("offline"), RatesTransportError),
            (HTTPError(build_bnm_url(PREVIOUS), 404, "Not Found", {}, BytesIO(b"<html/>")), RatesTransportError),
            (HTTPError(build_bnm_url(PREVIOUS), 503, "Unavailable", {}, BytesIO(b"")), RatesTransportError),
        ]
        for response, expected in cases:
            with self.subTest(response=response):
                fetcher = Mock(side_effect=[EMPTY, response])
                with self.assertRaises(expected):
                    load_latest_rates(TODAY, fetcher=fetcher)
                self.assertEqual(fetcher.call_count, 2)

    def test_search_is_bounded(self):
        fetcher = Mock(return_value=EMPTY)
        with self.assertRaises(NoPublicationsInRangeError):
            load_latest_rates(TODAY, fetcher=fetcher, max_days_back=2)
        self.assertEqual(fetcher.call_count, 3)


class ConversionTests(unittest.TestCase):
    def test_direct_reverse_cross_and_same_currency(self):
        snapshot = parse_bnm_xml(XML)
        cases = [
            ("100", "EUR", "MDL", "2000"),
            ("2000", "MDL", "EUR", "100"),
            ("2", "EUR", "JPY", "400"),
            ("2,125", "EUR", "EUR", "2.125"),
        ]
        for amount, source, target, expected in cases:
            with self.subTest(source=source, target=target):
                result = convert_amount(amount, source, target, snapshot)
                self.assertEqual(result.amount, Decimal(expected))
                self.assertEqual(result.date, snapshot.date)
                self.assertEqual(result.source, BNM_SOURCE)

    def test_amount_validation(self):
        self.assertEqual(parse_positive_amount(" 2,50 "), Decimal("2.50"))
        self.assertEqual(parse_positive_amount("2.50"), Decimal("2.50"))
        for value in ("", " ", "0", "-1", "abc", "1e3", "NaN", "2,5.0"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                parse_positive_amount(value)


class CacheTests(unittest.TestCase):
    def test_persists_between_instances_and_rejects_invalid_replacements(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            path = Path(folder) / "rates.json"
            self.assertIsNone(RateCache(path).load())
            snapshot = parse_bnm_xml(XML)
            RateCache(path).save(snapshot)
            for invalid in (b"<html/>", EMPTY):
                with self.subTest(invalid=invalid):
                    with self.assertRaises((InvalidRatesResponseError, NoPublicationError)):
                        RateCache(path).save(parse_bnm_xml(invalid))
                    self.assertEqual(RateCache(path).load(), snapshot)
            path.write_text("{", encoding="utf-8")
            self.assertIsNone(RateCache(path).load())
