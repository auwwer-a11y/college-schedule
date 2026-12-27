"""Parse text-based daily PDFs with ruled tables and merged cells."""

import re
from datetime import date

import pymupdf

from .scraper import clean, dates_in

PERIOD = re.compile(r"[1-9](?:\s*(?:пара|занятие))?", re.I)
ONE_HOUR = re.compile(r"\(\s*1\s*(?:час|ч\.?)\s*\)", re.I)
TEACHER = re.compile(r"(?:^|\s)([А-ЯЁ][а-яё-]+\s+[А-ЯЁ]\.\s*[А-ЯЁ]\.)$")
NOTICE = re.compile(r"экзаменационная сессия|учебная практика|производственная практика", re.I)
EMPTY = re.compile(r"[-–—]+|нет занятий|занятий нет", re.I)


class ParseError(ValueError):
    pass


def intersects(rect, top, bottom):
    return min(bottom, rect[3]) - max(top, rect[1]) > 1


def cell_info(text):
    text = clean(ONE_HOUR.sub("", text))
    match = TEACHER.search(text)
    if match and text[:match.start()].strip():
        return text[:match.start()].strip(), match[1]
    return text, None


def extract_group(table, matrix, header_index, group_col, right_col, offset, day, bells):
    groups = []
    for index in range(header_index + 1, len(matrix)):
        row = matrix[index]
        number = clean(row[offset])
        if PERIOD.fullmatch(number):
            period = int(number[0])
            if groups and period <= groups[-1][0]:
                raise ParseError("Номера пар повторяются или идут не по порядку")
            groups.append((period, [index]))
        elif number:
            raise ParseError(f"Неизвестный номер пары: {number}")
        elif groups:
            groups[-1][1].append(index)
        elif any(clean(value) for value in row[group_col:right_col]):
            raise ParseError("Занятие без номера пары")
    if not groups:
        raise ParseError("В таблице группы нет строк с номерами пар")

    # A rectangle yielded once by PyMuPDF can cover several periods.
    notices = set()
    lessons = []
    for number, indices in groups:
        top = table.rows[indices[0]].bbox[1]
        bottom = table.rows[indices[-1]].bbox[3]
        values = []
        for index in range(header_index + 1, indices[-1] + 1):
            row = table.rows[index]
            entry = []
            for column in range(group_col, right_col):
                cell = row.cells[column]
                value = clean(matrix[index][column])
                if cell and value and intersects(cell, top, bottom):
                    entry.append((column, matrix[index][column]))
            if entry:
                values.append(entry)
        blocks = []
        for entry in values:
            subject = next((clean(value) for column, value in entry if column == group_col), "")
            rooms = []
            for column, value in entry:
                if column > group_col:
                    rooms.extend(room for raw in re.split(r"[,;\n]", value)
                                 if (room := clean(raw)) and not EMPTY.fullmatch(room))
            if NOTICE.fullmatch(subject) and not rooms:
                notices.add(subject)
                continue
            if EMPTY.fullmatch(subject):
                subject = ""
            if not subject:
                if rooms and blocks:
                    blocks[-1][1].extend(rooms)
                elif rooms:
                    raise ParseError("Найдена аудитория без названия дисциплины")
                continue
            blocks.append((subject, rooms))

        if not blocks:
            continue
        category = "saturday" if day.weekday() == 5 else "weekday"
        hours = bells[category].get(str(number)) if day.weekday() < 6 else None
        if hours is None:
            raise ParseError(f"Для пары {number} на {day} нет подтверждённого времени звонков")
        if len(blocks) > 2:
            raise ParseError(f"У пары {number} больше двух частей")
        split = len(blocks) == 2 and all(ONE_HOUR.search(text) for text, _ in blocks)
        if len(blocks) == 2 and not split:
            raise ParseError(f"У пары {number} две записи без явной пометки «1 час»")
        for index, (text, rooms) in enumerate(blocks):
            subject, teacher = cell_info(text)
            if not subject:
                raise ParseError(f"Пустое название пары {number}")
            if split:
                start, end = hours[index]
            elif ONE_HOUR.search(text):
                raise ParseError(f"У пары {number} один час без указания, какой именно")
            else:
                start, end = hours[0][0], hours[-1][1]
            lessons.append({
                "number": number, "part": index + 1 if split else None,
                "subject": subject, "rooms": list(dict.fromkeys(rooms)), "teacher": teacher,
                "start": start, "end": end,
            })
    if len(notices) > 1 or (notices and lessons):
        raise ParseError("Примечание на весь день конфликтует с другими записями")
    return {
        "status": "notice" if notices else "classes" if lessons else "no_classes",
        "lessons": lessons, "notice": next(iter(notices), None),
    }


def parse_pdf(data, group, link_dates, bells):
    parsed = {}
    years = {day.year for day in link_dates}
    default_year = next(iter(years)) if len(years) == 1 else None
    try:
        with pymupdf.open(stream=data, filetype="pdf") as document:
            if not document.is_pdf or document.is_repaired or document.needs_pass or not len(document):
                raise ParseError("Повреждённый или закрытый PDF")
            for page in document:
                for table in page.find_tables().tables:
                    matrix = table.extract()
                    for index, row in enumerate(matrix):
                        columns = [i for i, value in enumerate(row) if re.fullmatch(r"\d{3}", clean(value))]
                        if len(columns) < 2:
                            continue
                        offset = columns[0] - 1
                        if offset < 1 or clean(row[offset]).casefold() not in ("", "№", "№ пары", "пара"):
                            continue
                        if any(clean(row[col]) for col in range(offset + 1, len(row)) if col not in columns):
                            continue
                        group_cols = [i for i in columns if clean(row[i]) == group]
                        if not group_cols:
                            continue
                        if len(group_cols) != 1:
                            raise ParseError("Неоднозначный заголовок группы")
                        date_text = " ".join(clean(value) for value in row[:offset])
                        table_dates = dates_in(date_text, default_year)
                        if not table_dates and len(link_dates) == 1 and not re.search(r"\d", date_text):
                            table_dates = link_dates
                        if len(table_dates) != 1:
                            raise ParseError("Дата таблицы не определена")
                        day = table_dates[0]
                        group_col = group_cols[0]
                        right_col = next((col for col in columns if col > group_col), len(row))
                        result = extract_group(table, matrix, index, group_col, right_col, offset, day, bells)
                        if day in parsed and parsed[day] != result:
                            raise ParseError(f"Разные таблицы группы за {day}")
                        parsed[day] = result
                        break
    except (RuntimeError, ValueError, IndexError, TypeError) as error:
        if isinstance(error, ParseError):
            raise
        raise ParseError(f"Не удалось прочитать PDF: {error}") from error
    if not parsed:
        raise ParseError(f"Таблица группы {group} не найдена или PDF не содержит читаемой разметки")
    if set(link_dates) - parsed.keys():
        raise ParseError("Дата ссылки расходится с датами таблиц группы")
    return parsed
