"""Update and validate the widget's single JSON feed."""

import argparse
import hashlib
import json
import logging
import os
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

from .parser import parse_pdf
from .scraper import client, discover, download

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config.json"
BELLS = ROOT / "data/bells.json"
SCHEDULE = ROOT / "data/schedule.json"
HTTP_ERRORS = (requests.RequestException, ValueError)
CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
SHA256 = re.compile(r"[0-9a-f]{64}")
LOG = logging.getLogger("college-schedule")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_url(url):
    parsed = urlsplit(url)
    require(parsed.scheme == "https" and parsed.hostname, f"Некорректная ссылка: {url}")


def validate_bells(bells):
    validate_url(bells["source_url"])
    require(SHA256.fullmatch(bells["sha256"]), "Некорректный SHA-256 звонков")
    for category in ("weekday", "saturday"):
        slots = bells[category]
        require(set(slots) == {str(number) for number in range(1, len(slots) + 1)} and slots,
                "Номера пар в звонках должны идти подряд с 1")
        previous_end = ""
        for number in range(1, len(slots) + 1):
            hours = slots[str(number)]
            require(len(hours) == 2, "Ожидалось два академических часа")
            for start, end in hours:
                require(CLOCK.fullmatch(start) and CLOCK.fullmatch(end) and previous_end < start < end,
                        "Некорректное время звонков")
                previous_end = end


def stamp(value):
    require(datetime.fromisoformat(value).utcoffset() is not None, "Время без часового пояса")


def validate_day(key, day):
    require(date.fromisoformat(key).isoformat() == day["date"] == key, "Дата не совпадает с ключом")
    validate_url(day["source_url"])
    stamp(day["updated_at"])
    for field in ("pdf_sha256", "bells_version"):
        require(SHA256.fullmatch(day[field]), f"Некорректный SHA-256: {field}")
    lessons = day["lessons"]
    status = day["status"]
    require(isinstance(lessons, list) and status in {"classes", "no_classes", "notice"},
            "Некорректный статус дня")
    require(bool(lessons) == (status == "classes") and bool(day["notice"]) == (status == "notice"),
            "Список занятий или примечание не соответствует статусу дня")
    keys = []
    previous_end = ""
    for lesson in lessons:
        number, part = lesson["number"], lesson["part"]
        require(type(number) is int and number > 0 and part in (None, 1, 2), "Некорректный номер пары")
        keys.append((number, part))
        require(isinstance(lesson["subject"], str) and lesson["subject"].strip(), "Пустая дисциплина")
        require(lesson["teacher"] is None or isinstance(lesson["teacher"], str), "Некорректный преподаватель")
        require(isinstance(lesson["rooms"], list) and all(isinstance(room, str) and room.strip()
                for room in lesson["rooms"]), "Некорректная аудитория")
        start, end = lesson["start"], lesson["end"]
        require(CLOCK.fullmatch(start) and CLOCK.fullmatch(end) and previous_end <= start < end,
                "Некорректное время пары")
        previous_end = end
    for number in {number for number, _ in keys}:
        require([part for current, part in keys if current == number] in ([None], [1, 2]),
                "Некорректные части пары")
    require([number for number, _ in keys] == sorted(number for number, _ in keys), "Нарушен порядок пар")


def validate(feed, config):
    require(feed["schema_version"] == 1 and feed["group"] == config["group"]
            and feed["timezone"] == config["timezone"], "Некорректная версия схемы, группа или часовой пояс")
    validate_url(feed["site_url"])
    check = feed["check"]
    require(check["status"] in {"never", "ok", "partial", "error"}, "Некорректный статус проверки")
    for field in ("checked_at", "last_successful_check_at"):
        if check[field] is not None:
            stamp(check[field])
    require(isinstance(check["errors"], list), "Некорректный список ошибок")
    for item in check["errors"]:
        validate_url(item["source_url"])
        require(isinstance(item["dates"], list) and isinstance(item["message"], str), "Некорректная ошибка")
        for day in item["dates"]:
            date.fromisoformat(day)
    for key, day in feed["days"].items():
        validate_day(key, day)
    for holiday in feed["holidays"]:
        require(date.fromisoformat(holiday["start"]) <= date.fromisoformat(holiday["end"]),
                "Некорректный интервал каникул")
        validate_url(holiday["source_url"])


def empty_feed(config):
    return {
        "schema_version": 1, "group": config["group"], "timezone": config["timezone"],
        "site_url": config["site_url"], "days": {}, "holidays": [],
        "check": {"status": "never", "checked_at": None, "last_successful_check_at": None, "errors": []},
    }


def update(config, bells, previous, session, now):
    site = config["site_url"]
    timestamp = now.isoformat(timespec="seconds")
    cutoff = (now.date() - timedelta(days=config["retention_days"])).isoformat()
    days = {key: day for key, day in previous["days"].items() if key >= cutoff}
    holidays = [item for item in previous["holidays"] if item["end"] >= cutoff]
    check = {
        "status": "ok", "checked_at": timestamp,
        "last_successful_check_at": previous["check"]["last_successful_check_at"], "errors": [],
    }
    feed = {**empty_feed(config), "days": days, "holidays": holidays, "check": check}

    def report(url, error, dates=()):
        LOG.warning("%s — %s", url, error)
        check["errors"].append({"source_url": url, "message": str(error), "dates": sorted(set(dates))})

    try:
        LOG.info("Проверка сайта колледжа: %s", site)
        links, bells_url, published_holidays = discover(download(session, site, limit=2 * 1024 * 1024), site)
        feed["holidays"] = [item for item in published_holidays if item["end"] >= cutoff]
    except HTTP_ERRORS as error:
        report(site, error)
        check["status"] = "error"
        return feed

    LOG.info("Сайт доступен. Ежедневных PDF: %d. Интервалов каникул: %d", len(links), len(published_holidays))
    try:
        if bells_url != bells["source_url"] or sha256(download(session, bells_url)) != bells["sha256"]:
            raise ValueError("PDF звонков изменился. Сверьте время и обновите data/bells.json.")
    except HTTP_ERRORS as error:
        report(bells_url, error)
        check["status"] = "partial"
        return feed

    bells_version = sha256(json.dumps(bells, sort_keys=True).encode())
    candidates = defaultdict(list)
    for link in links:
        prior = {key: day for key, day in days.items() if day["source_url"] == link.url}
        try:
            content = download(session, link.url)
            digest = sha256(content)
            if (prior and all(day["pdf_sha256"] == digest and day["bells_version"] == bells_version
                             for day in prior.values())
                    and all(day.isoformat() in prior for day in link.dates)):
                current = prior
                LOG.info("PDF не изменился: %s", link.url)
            else:
                current = {}
                for day, result in parse_pdf(content, config["group"], link.dates, bells).items():
                    key = day.isoformat()
                    record = {
                        **result, "date": key, "source_url": link.url,
                        "pdf_sha256": digest, "bells_version": bells_version, "updated_at": timestamp,
                    }
                    validate_day(key, record)
                    current[key] = record
                if prior.keys() - current.keys():
                    raise ValueError("Из изменённого PDF исчезли сохранённые даты")
                LOG.info("PDF проверен: %s (%s)", link.url, ", ".join(sorted(current)))
            for key, day in current.items():
                if key >= cutoff:
                    candidates[key].append(day)
        except HTTP_ERRORS as error:
            report(link.url, error, [day.isoformat() for day in link.dates] + list(prior))

    affected = {key for error in check["errors"] for key in error["dates"]}
    unknown = any(not error["dates"] for error in check["errors"])
    for key, records in candidates.items():
        if key in affected or unknown and key in days:
            continue
        first = records[0]
        if any((item["status"], item["lessons"], item["notice"]) !=
               (first["status"], first["lessons"], first["notice"]) for item in records[1:]):
            report(first["source_url"], f"Опубликованы противоречивые PDF на {key}", [key])
            continue
        days[key] = next((item for item in records if item == days.get(key)), first)
    if check["errors"]:
        check["status"] = "partial"
    else:
        check["last_successful_check_at"] = timestamp
    return feed


def save(path, feed):
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(feed, handle, indent=2, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate-only", action="store_true", help="проверить JSON без запросов к колледжу")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        config, bells = read(CONFIG), read(BELLS)
        validate_bells(bells)
        previous = read(SCHEDULE) if SCHEDULE.exists() else empty_feed(config)
        validate(previous, config)
        if args.validate_only:
            LOG.info("JSON прошёл проверку")
            return 0
        with client() as session:
            now = datetime.now(ZoneInfo(config["timezone"]))
            updated = update(config, bells, previous, session, now)
        validate(updated, config)
        save(SCHEDULE, updated)
        LOG.info("Результат проверки: %s. Сохранено дат: %d", updated["check"]["status"], len(updated["days"]))
        return 0 if updated["check"]["status"] == "ok" else 2
    except (ValueError, KeyError, TypeError, OSError) as error:
        LOG.error("Обновление не записано: %s", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
