import os
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import requests

from src.main import BELLS, CONFIG, empty_feed, read, sha256, update, validate, validate_bells
from src.parser import ParseError, parse_pdf
from src.scraper import discover
from fixtures.layout import pdf, row

CONFIG_DATA = read(CONFIG)
BELLS_DATA = read(BELLS)
SITE = CONFIG_DATA["site_url"]
BELL_URL = BELLS_DATA["source_url"]
DAILY_URL = "https://kistis.susu.ru/sample/18_01_27.pdf"
MONDAY = date(2027, 1, 18)
SATURDAY = date(2027, 1, 23)
NOW = datetime(2027, 1, 18, 7, tzinfo=ZoneInfo(CONFIG_DATA["timezone"]))
BELL_BYTES = b"synthetic bell PDF marker"
NORMAL = [row(1, "Математика Иванова А.Б.", "109/2"), row(2, "История", "200; 202")]
FULL_HTML = f"""<div itemprop="articleBody">
<p><a href="{BELL_URL}">Расписание звонков на 2026-2027 учебный год</a></p>
<p><a href="/semester.pdf">Расписание занятий на I семестр</a></p>
<p><a href="{DAILY_URL}">Изменения в расписании занятий на 18 января 2027</a></p>
<p>28 декабря 2026 — 10 января 2027 — каникулы</p>
</div>""".encode()


class ParserTests(unittest.TestCase):
    def parse(self, rows, day=MONDAY, title="18 января 2027", group="460"):
        return parse_pdf(pdf((title, rows, group)), "460", (day,), BELLS_DATA)[day]

    def test_normal_day_and_rooms(self):
        day = self.parse(NORMAL)
        self.assertEqual(day["status"], "classes")
        first, second = day["lessons"]
        self.assertEqual((first["subject"], first["teacher"], first["rooms"], first["end"]),
                         ("Математика", "Иванова А.Б.", ["109/2"], "10:05"))
        self.assertEqual(second["rooms"], ["200", "202"])
        self.assertNotIn("Соседняя группа", str(day))

    def test_saturday_and_missing_first_pair(self):
        day = self.parse([row(1), row(2, "История")], SATURDAY, "23 января 2027")
        (lesson,) = day["lessons"]
        self.assertEqual((lesson["number"], lesson["start"], lesson["end"], lesson["rooms"]),
                         (2, "10:15", "11:50", []))

    def test_split_pair_and_break(self):
        day = self.parse([row(1, "История (1 час)", "109"), row(None, "Физика (1 час)", "200")])
        self.assertEqual([(item["part"], item["start"], item["end"]) for item in day["lessons"]],
                         [(1, "08:30", "09:15"), (2, "09:20", "10:05")])

    def test_empty_day_is_confirmed_by_table(self):
        self.assertEqual(self.parse([row(1), row(2)])["status"], "no_classes")

    def test_vertical_merge(self):
        day = self.parse([row(1, "Практикум", "109"), row(2, None, None)])
        self.assertEqual([(item["number"], item["rooms"]) for item in day["lessons"]],
                         [(1, ["109"]), (2, ["109"])])

    def test_document_for_multiple_days(self):
        data = pdf(("18 января 2027", NORMAL, "460"), ("23 января 2027", NORMAL, "460"))
        self.assertEqual(set(parse_pdf(data, "460", (MONDAY, SATURDAY), BELLS_DATA)), {MONDAY, SATURDAY})
        self.assertEqual(set(parse_pdf(data, "460", (MONDAY,), BELLS_DATA)), {MONDAY, SATURDAY})

    def test_missing_group(self):
        with self.assertRaisesRegex(ParseError, "группы 460"):
            self.parse(NORMAL, group="462")

    def test_corrupt_pdf(self):
        with self.assertRaises(ParseError):
            parse_pdf(b"%PDF-1.6\n corrupt", "460", (MONDAY,), BELLS_DATA)

    def test_dates_must_agree(self):
        with self.assertRaisesRegex(ParseError, "расходится"):
            self.parse(NORMAL, title="19 января 2027")


class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.first = pdf(("18 января 2027", NORMAL, "460"))
        cls.changed = pdf(("18 января 2027", [row(1), row(2, "Новая дисциплина", "300")], "460"))

    def run_update(self, payload=None, previous=None, html=FULL_HTML, network_error=False, now=NOW):
        def fake_download(_session, url, **_kwargs):
            if url == SITE and network_error:
                raise requests.ConnectionError("искусственный обрыв сети")
            return {SITE: html, BELL_URL: BELL_BYTES, DAILY_URL: payload or self.first}[url]

        with patch("src.main.download", side_effect=fake_download):
            result = update(CONFIG_DATA, {**BELLS_DATA, "sha256": sha256(BELL_BYTES)},
                            previous or empty_feed(CONFIG_DATA), None, now)
        validate(result, CONFIG_DATA)
        return result

    def test_site_links_and_holidays(self):
        links, bell_url, holidays = discover(FULL_HTML, SITE)
        self.assertEqual([(item.url, item.dates) for item in links], [(DAILY_URL, (MONDAY,))])
        self.assertEqual(bell_url, BELL_URL)
        self.assertEqual((holidays[0]["start"], holidays[0]["end"]), ("2026-12-28", "2027-01-10"))
        validate_bells(BELLS_DATA)

    def test_changed_pdf_fully_replaces_day(self):
        before = self.run_update()
        after = self.run_update(self.changed, before)
        earlier = before["days"][str(MONDAY)]
        later = after["days"][str(MONDAY)]
        self.assertNotEqual(earlier["pdf_sha256"], later["pdf_sha256"])
        self.assertEqual([item["subject"] for item in later["lessons"]], ["Новая дисциплина"])

    def test_unchanged_pdf_does_not_need_parsing(self):
        before = self.run_update()
        with patch("src.main.parse_pdf", side_effect=AssertionError("unchanged PDF was parsed")):
            after = self.run_update(previous=before, now=NOW.replace(hour=15))
        self.assertEqual(before["days"], after["days"])
        self.assertNotEqual(before["check"]["checked_at"], after["check"]["checked_at"])

    def test_network_and_corrupt_pdf_preserve_previous_days(self):
        before = self.run_update()
        offline = self.run_update(previous=before, network_error=True)
        invalid = self.run_update(payload=b"bad", previous=before)
        self.assertEqual(offline["check"]["status"], "error")
        self.assertEqual(invalid["check"]["status"], "partial")
        self.assertEqual(invalid["check"]["errors"][0]["dates"], [str(MONDAY)])
        self.assertEqual(before["days"], offline["days"])
        self.assertEqual(before["days"], invalid["days"])

    def test_no_pdf_does_not_imply_no_classes(self):
        html = FULL_HTML.replace(b'<p><a href="' + DAILY_URL.encode(), b'<!--<p><a href="' + DAILY_URL.encode())
        html = html.replace(b'</a></p>\n<p>28', b'</a></p>-->\n<p>28')
        result = self.run_update(html=html)
        self.assertEqual(result["check"]["status"], "ok")
        self.assertEqual(result["days"], {})

    def test_retention_uses_local_calendar(self):
        before = self.run_update()
        self.assertIn(str(MONDAY), self.run_update(previous=before, now=NOW.replace(day=19))["days"])
        later = self.run_update(previous=before, now=NOW.replace(month=3), network_error=True)
        self.assertNotIn(str(MONDAY), later["days"])


@unittest.skipUnless(os.environ.get("COLLEGE_REAL_FIXTURES"), "локальные файлы с сайта не переданы")
class SourceTests(unittest.TestCase):
    def test_real_daily_and_bells(self):
        root = Path(os.environ["COLLEGE_REAL_FIXTURES"])
        links, url, holidays = discover((root / "page.html").read_bytes(), SITE)
        self.assertEqual(url, BELL_URL)
        self.assertEqual(sha256((root / "bells.pdf").read_bytes()), BELLS_DATA["sha256"])
        self.assertIn("2027-01-10", [item["end"] for item in holidays])
        result = parse_pdf((root / "daily.pdf").read_bytes(), "460", links[0].dates, BELLS_DATA)
        self.assertEqual(result[date(2026, 12, 25)], {
            "status": "notice", "lessons": [], "notice": "экзаменационная сессия",
        })


if __name__ == "__main__":
    unittest.main()
