// Scriptable. Параметр виджета: raw URL файла data/schedule.json.
const DEFAULT_FEED_URL = "https://raw.githubusercontent.com/auwwer-a11y/college-schedule/main/data/schedule.json";
const COLLEGE_URL = "https://kistis.susu.ru/index.php/students/raspisanie";
const OFFSET = 5 * 60 * 60 * 1000;
const DAY = 24 * 60 * 60 * 1000;
const STALE_AFTER = 30 * 60 * 60 * 1000;
const LABELS = {
  holiday: "Каникулы",
  no_classes: "Занятий нет",
  unpublished: "Расписание не опубликовано",
  error: "Не удалось получить расписание",
  never: "Ожидается первая проверка",
};
const MONTHS = [
  "янв.", "февр.", "марта", "апр.", "мая", "июня",
  "июля", "авг.", "сент.", "окт.", "нояб.", "дек.",
];

function dayKey(epoch) {
  return new Date(epoch + OFFSET).toISOString().slice(0, 10);
}

function atTime(day, time) {
  return Date.parse(day + "T" + time + ":00+05:00");
}

function dayLabel(day) {
  const [, month, number] = day.split("-").map(Number);
  return number + " " + MONTHS[month - 1];
}

function grouped(lessons) {
  const groups = new Map();
  for (const lesson of lessons) {
    if (!groups.has(lesson.number)) groups.set(lesson.number, []);
    groups.get(lesson.number).push(lesson);
  }
  return [...groups.values()];
}

function model(feed, now, offline, configured = true) {
  const today = dayKey(now);
  const tomorrow = dayKey(now + DAY);
  const todayRecord = feed?.days[today];
  const last = todayRecord?.lessons[todayRecord.lessons.length - 1];
  const date = last && now >= atTime(today, last.end) ? tomorrow : today;
  const record = feed?.days[date];
  const holiday = feed?.holidays.find(item => item.start <= date && date <= item.end);
  const check = feed?.check;
  const affected = check?.errors.some(item => !item.dates.length || item.dates.includes(date));
  const failed = !feed || check.status === "error" || affected;
  const classes = record?.status === "classes";
  const lessons = classes ? record.lessons.map(item => ({
    ...item,
    phase: now >= atTime(date, item.end) ? "done" : now >= atTime(date, item.start) ? "now" : "later",
  })) : [];
  const focus = lessons.find(item => item.phase === "now") || lessons.find(item => item.phase === "later");
  const nextBoundary = [atTime(tomorrow, "00:00")];
  for (const lesson of lessons) {
    nextBoundary.push(atTime(date, lesson.start), atTime(date, lesson.end));
  }

  const stale = feed && check.status !== "never" &&
    (!check.last_successful_check_at || now - Date.parse(check.last_successful_check_at) > STALE_AFTER);
  const warning = [
    offline && feed ? "Офлайн" : failed && feed ? "Ошибка источника" : "",
    stale ? "Данные устарели" : "",
  ].filter(Boolean).join(" · ");
  const status = classes ? "classes" : record?.status === "notice" ? "notice" :
    holiday ? "holiday" : record?.status === "no_classes" ? "no_classes" :
    failed ? "error" : check.status === "never" ? "never" : "unpublished";
  const details = !configured ? "Укажите ссылку на JSON в параметре виджета" :
    status === "notice" ? record.notice : LABELS[status];
  const remaining = grouped(lessons.filter(item => item.phase !== "done")).length;
  const refresh = Math.min(now + (offline || failed ? 30 : 60) * 60000,
    ...nextBoundary.filter(boundary => boundary > now).map(boundary => boundary + 5000));
  return {
    date, tomorrow: date === tomorrow, lessons, focus, details, status, remaining, warning,
    refresh, updated: record?.updated_at || check?.last_successful_check_at,
  };
}

function validFeed(feed) {
  const clock = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
  return feed?.schema_version === 1 && feed.group === "460" &&
    feed.timezone === "Asia/Yekaterinburg" && feed.days && typeof feed.days === "object" &&
    Array.isArray(feed.holidays) && typeof feed.check?.status === "string" &&
    Array.isArray(feed.check.errors) &&
    feed.check.errors.every(item => Array.isArray(item.dates)) &&
    feed.holidays.every(item => typeof item.start === "string" && typeof item.end === "string") &&
    Object.values(feed.days).every(day => Array.isArray(day.lessons) && day.lessons.every(item =>
      typeof item.subject === "string" && Array.isArray(item.rooms) &&
      clock.test(item.start) && clock.test(item.end)));
}

async function load(url) {
  if (!/^https:\/\//i.test(url)) return { feed: null, offline: false, configured: false };
  const fm = FileManager.local();
  const path = fm.joinPath(fm.documentsDirectory(), "college-schedule-460-cache.json");
  let cached = null;
  try {
    if (fm.fileExists(path)) {
      const file = JSON.parse(fm.readString(path));
      if (file.url === url && validFeed(file.feed)) cached = file.feed;
    }
  } catch (error) {
    console.log("Кеш: " + error);
  }
  try {
    const request = new Request(url);
    request.timeoutInterval = 12;
    const feed = await request.loadJSON();
    if (request.response.statusCode !== 200 || !validFeed(feed)) {
      throw new Error("Сервер вернул некорректный JSON");
    }
    try {
      fm.writeString(path, JSON.stringify({ url, feed }));
    } catch (error) {
      console.log("Запись кеша: " + error);
    }
    return { feed, offline: false, configured: true };
  } catch (error) {
    console.log("Расписание: " + error);
    return { feed: cached, offline: true, configured: true };
  }
}

function palette() {
  const dynamic = (light, dark) => Color.dynamic(new Color(light), new Color(dark));
  return {
    background: dynamic("#F7F9FC", "#15191F"),
    text: dynamic("#141D29", "#EEF3FA"),
    secondary: dynamic("#536177", "#A9B6C7"),
    muted: dynamic("#647084", "#8995A6"),
    accent: dynamic("#0759BA", "#79B7FF"),
  };
}

function text(stack, value, font, color, lines = 1, scale = 0.8) {
  const item = stack.addText(String(value));
  item.font = font;
  item.textColor = color;
  item.lineLimit = lines;
  item.minimumScaleFactor = scale;
  return item;
}

function updateLabel(iso) {
  if (!iso || !Number.isFinite(Date.parse(iso))) return "Данные ещё не обновлялись";
  const local = new Date(Date.parse(iso) + OFFSET).toISOString();
  return "Обновлено " + dayLabel(local.slice(0, 10)) + " " + local.slice(11, 16);
}

function render(view, family) {
  const widget = new ListWidget();
  const colors = palette();
  const large = family === "large";
  widget.backgroundColor = colors.background;
  const dense = family === "medium" && view.lessons.length > 8;
  widget.setPadding(dense ? 8 : 12, 14, dense ? 8 : 12, 14);
  widget.url = COLLEGE_URL;
  widget.refreshAfterDate = new Date(view.refresh);

  const header = widget.addStack();
  header.centerAlignContent();
  text(header, (view.tomorrow ? "Завтра" : "Сегодня") + " · " + dayLabel(view.date),
    Font.semiboldSystemFont(12), colors.secondary);
  if (large && view.status === "classes") {
    header.addSpacer();
    text(header, "Осталось пар: " + view.remaining, Font.semiboldSystemFont(11), colors.secondary);
  }

  if (view.status !== "classes") {
    widget.addSpacer();
    text(widget, view.details, Font.boldSystemFont(17), colors.text, 4);
    widget.addSpacer();
  } else if (family === "small") {
    const lesson = view.focus;
    const current = lesson.phase === "now";
    const color = current ? colors.accent : colors.text;
    widget.addSpacer(5);
    text(widget, (current ? "До " + lesson.end : "В " + lesson.start) + " · Пара " + lesson.number,
      Font.semiboldSystemFont(12), color);
    widget.addSpacer();
    text(widget, lesson.subject, Font.boldSystemFont(18), color, 3, 0.65);
    widget.addSpacer(4);
    if (lesson.rooms.length) {
      text(widget, lesson.rooms.join(", "), Font.semiboldSystemFont(13), colors.secondary, 2);
    }
    widget.addSpacer();
  } else {
    const groups = grouped(view.lessons);
    const lines = view.lessons.length;
    const size = large ? (lines > 9 ? 11 : 13) : (lines > 8 ? 8 : lines > 6 ? 9 : 11);
    const gap = large ? (lines > 8 ? 2 : 4) : (lines > 7 ? 0 : 1);
    widget.addSpacer(large ? 9 : 3);
    for (const group of groups) {
      for (const lesson of group) {
        const row = widget.addStack();
        row.centerAlignContent();
        const active = lesson === view.focus;
        const color = active ? colors.accent : lesson.phase === "done" ? colors.muted : colors.text;
        const number = row.addStack();
        number.size = new Size(large ? 25 : 19, 0);
        text(number, String(lesson.number) + (lesson.part ? "." + lesson.part : ""),
          Font.semiboldSystemFont(size), color);
        const timing = row.addStack();
        timing.size = new Size((large ? 78 : 74) * size / 13, 0);
        text(timing, lesson.start + "–" + lesson.end, Font.mediumSystemFont(size - 1), color);
        const title = row.addStack();
        text(title, lesson.subject, active ? Font.semiboldSystemFont(size) : Font.systemFont(size),
          color, large && lines <= 7 ? 2 : 1, 0.65);
        if (lesson.rooms.length) {
          row.addSpacer();
          const rooms = row.addStack();
          rooms.size = new Size(large ? 63 : 49, 0);
          text(rooms, lesson.rooms.join(", "), Font.semiboldSystemFont(size), color,
            large && lines <= 7 ? 2 : 1);
        }
        if (gap) widget.addSpacer(gap);
      }
    }
    widget.addSpacer();
  }
  if (large) text(widget, updateLabel(view.updated), Font.systemFont(10), colors.secondary);
  if (view.warning) text(widget, view.warning, Font.semiboldSystemFont(10), colors.secondary);
  return widget;
}

async function run() {
  const url = (args.widgetParameter || DEFAULT_FEED_URL).trim();
  const { feed, offline, configured } = await load(url);
  const family = config.widgetFamily || "medium";
  const widget = render(model(feed, Date.now(), offline, configured), family);
  if (config.runsInWidget) Script.setWidget(widget);
  else await widget.presentMedium();
  Script.complete();
}

if (typeof module !== "undefined" && typeof Script === "undefined") {
  module.exports = { model, validFeed, render, load };
} else {
  run().catch(error => {
    console.log(String(error));
    const widget = new ListWidget();
    widget.addText("Не удалось открыть расписание");
    widget.url = COLLEGE_URL;
    Script.setWidget(widget);
    Script.complete();
  });
}
