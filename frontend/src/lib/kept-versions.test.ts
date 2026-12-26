import assert from "node:assert/strict";
import test from "node:test";
import { backupsLink, keptKeyForFile } from "./kept-versions.ts";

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

test("the link into Backups carries the title, and the episode with its season", () => {
  const title = { mediaType: "tvshows", folder: "Example Show (2024)", key: null, label: "" };
  assert.deepEqual(backupsLink(title), {
    tab: "backups",
    library: "shows",
    title: "Example Show (2024)",
    season: undefined,
    episode: undefined,
  });
  assert.deepEqual(backupsLink({ ...title, key: "S02E05" }, "anime"), {
    tab: "backups",
    library: "anime",
    title: "Example Show (2024)",
    season: 2,
    episode: "S02E05",
  });
  const film = backupsLink({
    mediaType: "movies",
    folder: "Example Film (2020)",
    key: "movie",
    label: "",
  });
  assert.equal(film.library, "movies");
  assert.equal(film.episode, "movie");
  assert.equal(film.season, undefined);
});
