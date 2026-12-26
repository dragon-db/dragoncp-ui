import assert from "node:assert/strict";
import test from "node:test";
import { keptKeyForFile } from "./kept-versions.ts";

const kept = (...keys: string[]) => Object.fromEntries(keys.map((key) => [key, { versions: 1 }]));
const RANGE = ["S01E01", "S01E02", "S01E03"];

test("the badge finds a version kept for any episode of a range", () => {
  assert.equal(keptKeyForFile("tvshows", kept("S01E02"), RANGE), "S01E02");
  assert.equal(keptKeyForFile("tvshows", kept("S01E03"), RANGE), "S01E03");
  assert.equal(keptKeyForFile("tvshows", kept("S01E01", "S01E03"), RANGE), "S01E01");
});

test("with nothing kept for it, a file answers with its first episode", () => {
  assert.equal(keptKeyForFile("tvshows", kept("S01E07"), RANGE), "S01E01");
  assert.equal(keptKeyForFile("tvshows", undefined, RANGE), "S01E01");
});

test("a file the server found no episode in has no key", () => {
  assert.equal(keptKeyForFile("anime", kept("S01E13"), []), null);
  assert.equal(keptKeyForFile("anime", kept("S01E13"), undefined), null);
});

test("a movie has one key", () => {
  assert.equal(keptKeyForFile("movies", {}, undefined), "movie");
});
