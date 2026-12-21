import assert from "node:assert/strict";
import { test } from "node:test";
import { formatBytes, formatDuration, formatSize, formatSpeed } from "./units.ts";

const KIB = 1024;
const MIB = 1024 ** 2;
const GIB = 1024 ** 3;
const TIB = 1024 ** 4;

test("no time at all has no words", () => {
  assert.equal(formatDuration(0), "");
  assert.equal(formatDuration(-5), "");
  assert.equal(formatDuration(null), "");
  assert.equal(formatDuration(undefined), "");
  assert.equal(formatDuration(Number.NaN), "");
  assert.equal(formatDuration(Number.POSITIVE_INFINITY), "");
});

test("under a minute is whole seconds, and never '60 s'", () => {
  assert.equal(formatDuration(0.2), "1 s");
  assert.equal(formatDuration(1), "1 s");
  assert.equal(formatDuration(40), "40 s");
  assert.equal(formatDuration(59.4), "59 s");
  assert.equal(formatDuration(59.6), "1 min");
  assert.equal(formatDuration(60), "1 min");
});

test("minutes, then hours with what is left over", () => {
  assert.equal(formatDuration(5 * 60), "5 min");
  assert.equal(formatDuration(59 * 60), "59 min");
  assert.equal(formatDuration(3600), "1 h");
  assert.equal(formatDuration(80 * 60), "1 h 20 min");
  assert.equal(formatDuration(23 * 3600 + 59 * 60), "23 h 59 min");
});

test("a part that rounds up to a whole rolls over into the next unit", () => {
  assert.equal(formatDuration(3599.6), "1 h");
  assert.equal(formatDuration(17 * 3600 + 59 * 60 + 40), "18 h");
  assert.equal(formatDuration(23 * 3600 + 59 * 60 + 40), "1 d");
  assert.equal(formatDuration(24 * 3600), "1 d");
  assert.equal(formatDuration(47 * 3600 + 40 * 60), "2 d");
});

test("a day and over is days and hours", () => {
  assert.equal(formatDuration(51 * 3600), "2 d 3 h");
  assert.equal(formatDuration(25 * 3600 + 10 * 60), "1 d 1 h");
  assert.equal(formatDuration(400 * 86400), "400 d");
});

test("a speed is never shown as less than 1 KiB/s while something moves", () => {
  assert.equal(formatSpeed(null), "0 KiB/s");
  assert.equal(formatSpeed(undefined), "0 KiB/s");
  assert.equal(formatSpeed(0), "0 KiB/s");
  assert.equal(formatSpeed(-10), "0 KiB/s");
  assert.equal(formatSpeed(100), "1 KiB/s");
  assert.equal(formatSpeed(640 * KIB), "640 KiB/s");
  assert.equal(formatSpeed(12.4 * MIB), "12.4 MiB/s");
  assert.equal(formatSpeed(1.5 * GIB), "1.50 GiB/s");
});

test("a size is in binary units, finer as it gets smaller", () => {
  assert.equal(formatSize(null), "—");
  assert.equal(formatSize(undefined), "—");
  assert.equal(formatSize(0), "0 MiB");
  assert.equal(formatSize(300 * MIB), "300 MiB");
  assert.equal(formatSize(1.5 * GIB), "1.5 GiB");
  assert.equal(formatSize(37 * GIB), "37 GiB");
  assert.equal(formatSize(1500 * GIB), "1,500 GiB");
  assert.equal(formatSize(12.34 * TIB), "12.3 TiB");
  assert.equal(formatSize(-2 * GIB), "-2.0 GiB");
});

test("a size under 1 MiB is in KiB, and never '0 MiB' for something", () => {
  assert.equal(formatBytes(null), "—");
  assert.equal(formatBytes(undefined), "—");
  assert.equal(formatBytes(0), "0 MiB");
  assert.equal(formatBytes(1), "1 KiB");
  assert.equal(formatBytes(640 * KIB), "640 KiB");
  assert.equal(formatBytes(MIB), "1 MiB");
  assert.equal(formatBytes(37 * GIB), "37 GiB");
});
