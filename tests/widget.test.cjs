const { test } = require("node:test");
const assert = require("node:assert/strict");
const { model, validFeed, render, load } = require("../ios/widget.js");

const at = value => Date.parse(value + "+05:00");
const lesson = (number, start, end, extra = {}) => ({
  number, start, end, part: null, subject: "Информационные системы и базы данных",
  rooms: ["214", "315"], teacher: null, ...extra,
});
const day = (date, lessons, status = "classes", notice = null) => ({
  date, lessons, status, notice, updated_at: "2027-01-18T07:00:00+05:00",
});
const feed = {
  schema_version: 1, group: "460", timezone: "Asia/Yekaterinburg",
  check: { status: "ok", last_successful_check_at: "2027-01-18T07:00:00+05:00", errors: [] },
  holidays: [{ start: "2026-12-28", end: "2027-01-10" }],
  days: {
    "2027-01-18": day("2027-01-18", [
      lesson(2, "10:25", "12:00"),
      lesson(3, "12:30", "13:15", { part: 1 }),
      lesson(3, "13:20", "14:05", { part: 2 }),
    ]),
  },
};

test("до занятий, во время пары и на перемене", () => {
  const before = model(feed, at("2027-01-18T09:00:00"), false);
  assert.equal(before.date, "2027-01-18");
  assert.equal(before.focus.number, 2);
  assert.equal(before.remaining, 2);
  assert.equal(before.focus.phase, "later");
  const during = model(feed, at("2027-01-18T10:30:00"), false);
  assert.equal(during.focus.phase, "now");
  const between = model(feed, at("2027-01-18T12:05:00"), false);
  assert.equal(between.focus.number, 3);
  assert.equal(between.lessons[0].phase, "done");
  assert.equal(between.remaining, 1);
  const split = model(feed, at("2027-01-18T13:16:00"), false);
  assert.equal(split.focus.part, 2);
  assert.equal(split.focus.phase, "later");
  assert.equal(split.refresh, at("2027-01-18T13:20:05"));
});

test("после последней пары и в полночь по Челябинску", () => {
  const after = model(feed, at("2027-01-18T14:05:00"), false);
  assert.equal(after.date, "2027-01-19");
  assert.equal(after.status, "unpublished");
  assert.equal(after.tomorrow, true);
  const late = model(feed, at("2027-01-18T23:59:50"), false);
  assert.equal(late.refresh, at("2027-01-19T00:00:05"));
  const midnight = model(feed, at("2027-01-19T00:00:00"), false);
  assert.equal(midnight.date, "2027-01-19");
  assert.equal(midnight.tomorrow, false);
});

test("каникулы, подтверждённый пустой день, непубликация и ошибка различаются", () => {
  assert.equal(model(feed, at("2027-01-10T12:00:00"), false).status, "holiday");
  const empty = { ...feed, days: { "2027-01-19": day("2027-01-19", [], "no_classes") } };
  assert.equal(model(empty, at("2027-01-19T12:00:00"), false).status, "no_classes");
  assert.equal(model(feed, at("2027-01-19T12:00:00"), false).status, "unpublished");
  const failed = { ...feed, check: { ...feed.check, status: "error", errors: [{ dates: [] }] } };
  assert.equal(model(failed, at("2027-01-19T12:00:00"), false).status, "error");
  assert.equal(model(failed, at("2027-01-18T12:00:00"), false).warning, "Ошибка источника");
  assert.equal(model(feed, at("2027-01-20T12:00:00"), true).warning, "Офлайн · Данные устарели");
});

test("три размера строятся через интерфейсы Scriptable", () => {
  class Stack {
    constructor() { this.children = []; }
    addStack() { const stack = new Stack(); this.children.push(stack); return stack; }
    addText(value) { const item = { value }; this.children.push(item); return item; }
    addSpacer() {}
    centerAlignContent() {}
    setPadding() {}
  }
  global.ListWidget = Stack;
  global.Color = class { static dynamic(light) { return light; } };
  global.Font = {
    semiboldSystemFont: x => x, systemFont: x => x, mediumSystemFont: x => x, boldSystemFont: x => x,
  };
  global.Size = class {};
  const view = model(feed, at("2027-01-18T12:40:00"), false);
  const values = stack => stack.children.flatMap(item => item.children ? values(item) : item.value);
  for (const size of ["small", "medium", "large"]) {
    const widget = render(view, size);
    const contents = values(widget);
    assert.match(widget.url, /kistis\.susu\.ru/);
    assert.ok(widget.refreshAfterDate instanceof Date);
    assert.ok(contents.includes(view.focus.subject));
    assert.ok(contents.includes("214, 315"));
    assert.equal(contents.some(item => item.includes("Обновлено")), size === "large");
  }
});

test("кеш используется офлайн только для того же URL", async () => {
  let payload = null;
  let offline = false;
  global.FileManager = { local: () => ({
    joinPath: (_, name) => name, documentsDirectory: () => "/",
    fileExists: () => payload !== null, writeString: (_, value) => { payload = value; },
    readString: () => payload,
  }) };
  global.Request = class {
    response = { statusCode: 200 };
    async loadJSON() {
      if (offline) throw new Error("offline");
      return feed;
    }
  };
  const url = "https://example.com/schedule.json";
  assert.ok(validFeed(feed));
  assert.equal((await load(url)).offline, false);
  offline = true;
  const cached = await load(url);
  assert.equal(cached.offline, true);
  assert.deepEqual(cached.feed, feed);
  assert.equal((await load("https://example.com/other.json")).feed, null);
});
