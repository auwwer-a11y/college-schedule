"""Discover officially labelled daily PDFs, the bell schedule and holiday notices."""

import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

MONTHS = (
    "января февраля марта апреля мая июня июля августа сентября октября ноября декабря"
).split()
DATE = re.compile(
    rf"(?<!\d)(?:(\d{{1,2}})\s+({'|'.join(MONTHS)})(?:\s+(20\d{{2}}))?"
    r"|(20\d{2})-(\d{2})-(\d{2})|(\d{1,2})[./_-](\d{1,2})[./_-](20\d{2}|\d{2}))(?!\d)", re.I
)
DAILY = re.compile(r"изменени\w*\s+(?:в\s+)?расписани\w*|расписани\w*\s+изменени\w*", re.I)


def clean(value):
    return " ".join((value or "").split())


def dates_in(text, default_year=None):
    """Read calendar dates with an explicit or unambiguous contextual year."""
    result = []
    for match in DATE.finditer(clean(text)):
        day, month, year, iso_year, iso_month, iso_day, numeric_day, numeric_month, numeric_year = match.groups()
        if day:
            month = MONTHS.index(month.lower()) + 1
        elif iso_year:
            day, month, year = iso_day, int(iso_month), iso_year
        else:
            day, month, year = numeric_day, int(numeric_month), numeric_year
        year = int(year) if year else default_year
        if year is None:
            continue
        if year < 100:
            year += 2000
        try:
            result.append(date(year, month, int(day)))
        except ValueError:
            continue
    return tuple(dict.fromkeys(result))


@dataclass(frozen=True)
class DailyLink:
    url: str
    dates: tuple[date, ...]


def client():
    session = requests.Session()
    retry = Retry(
        total=2, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",), raise_on_status=False,
    )
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers["User-Agent"] = "CollegeSchedule/1.0 (daily schedule reader)"
    return session


def download(session, url, limit=15 * 1024 * 1024):
    with session.get(url, timeout=(8, 20), stream=True) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError(f"Слишком большой ответ: {url}")
        return bytes(data)


def discover(html, site_url):
    soup = BeautifulSoup(html, "html.parser")
    article = soup.select_one('[itemprop="articleBody"]')
    if article is None:
        raise ValueError("На странице нет блока расписания")
    daily, bells, holidays = {}, set(), []
    for anchor in article.find_all("a", href=True):
        url = urljoin(site_url, anchor["href"])
        target = urlsplit(url)
        if target.scheme != "https" or target.netloc != urlsplit(site_url).netloc:
            continue
        if not target.path.lower().endswith(".pdf"):
            continue
        label = clean(anchor.get_text(" ", strip=True))
        if re.search(r"расписани\w*\s+звонков", label, re.I):
            bells.add(url)
            continue
        if re.search(r"семестр|учебн\w*\s+год", label, re.I):
            continue
        parent = anchor.find_parent(["p", "li"])
        context = clean(parent.get_text(" ", strip=True)) if parent else ""
        if DAILY.search(label) or ((not label or DATE.search(label)) and DAILY.search(context)):
            explicit = dates_in(label) or dates_in(target.path) or dates_in(context)
            daily[url] = tuple(dict.fromkeys((*daily.get(url, ()), *explicit)))

    for node in article.find_all(["p", "li"]):
        label = clean(node.get_text(" ", strip=True))
        if not re.search(r"\bканикулы\b", label, re.I) or re.search(
            r"\b(?:перенос\w*|отмен\w*|планиру\w*|возможн\w*|не)\b", label, re.I
        ):
            continue
        matches = list(DATE.finditer(label))
        explicit = dates_in(label)
        if not explicit or len(matches) not in (1, 2):
            continue
        dates = dates_in(label, explicit[-1].year)
        if len(matches) == 2:
            if len(dates) != 2 or not re.fullmatch(
                r"\s*(?:[-–—]|по)\s*", label[matches[0].end():matches[1].start()], re.I
            ):
                continue
            start, end = dates
            if end < start and matches[0].group(2) and not matches[0].group(3):
                start = start.replace(year=start.year - 1)
        else:
            start = end = dates[0]
        if start <= end and (end - start).days <= 90:
            holidays.append({"start": start.isoformat(), "end": end.isoformat(), "source_url": site_url})

    if len(bells) != 1:
        raise ValueError("Ожидалась одна однозначная ссылка на расписание звонков")
    return [DailyLink(url, dates) for url, dates in daily.items()], bells.pop(), holidays
