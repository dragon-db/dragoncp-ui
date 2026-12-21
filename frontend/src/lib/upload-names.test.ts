import assert from "node:assert/strict";
import { test } from "node:test";
import {
  companionName,
  episodeMark,
  goesWith,
  langProblem,
  languageName,
  matchVideo,
  readTags,
  splitEnding,
} from "./upload-names.ts";

const PILOT = "Example Show - S01E01 - Pilot.mkv";
const SECOND = "Example Show - S01E02 - Second.mkv";
const FILM = "Example Film (2020).mkv";

test("a name is split at its last dot", () => {
  assert.deepEqual(splitEnding("A.B.C.srt"), ["A.B.C", ".srt"]);
  assert.deepEqual(splitEnding("noending"), ["noending", ""]);
  assert.deepEqual(splitEnding(".hidden"), [".hidden", ""]);
});

test("the language and marks already in a file's name are read", () => {
  assert.deepEqual(readTags("Some.Release.S01E02.eng.forced.srt"), {
    lang: "eng",
    forced: true,
    sdh: false,
  });
  assert.deepEqual(readTags("Film.en.sdh.srt"), { lang: "en", forced: false, sdh: true });
  assert.deepEqual(readTags("Film.default.hin.srt"), { lang: "hin", forced: false, sdh: false });
  assert.deepEqual(readTags("Film.pt-BR.srt"), { lang: "pt-BR", forced: false, sdh: false });
  assert.deepEqual(readTags("Film.srt"), { lang: "", forced: false, sdh: false });
});

test("hi is hard of hearing, never Hindi", () => {
  assert.deepEqual(readTags("Film.hi.srt"), { lang: "", forced: false, sdh: true });
  assert.match(langProblem("hi"), /hin/);
  assert.equal(langProblem("hin"), "");
  assert.equal(languageName("hin"), "Hindi");
  assert.equal(languageName("hi"), "");
});

test("a part that is not a language stops the reading", () => {
  assert.deepEqual(readTags("A.B.C.1080p.x264-GRP.srt"), { lang: "", forced: false, sdh: false });
  // The name itself is never taken for a language.
  assert.deepEqual(readTags("en.srt"), { lang: "", forced: false, sdh: false });
});

test("a typed language code is checked", () => {
  assert.equal(langProblem(""), "");
  assert.equal(langProblem("en"), "");
  assert.equal(langProblem("pt-BR"), "");
  assert.notEqual(langProblem("english please"), "");
  assert.notEqual(langProblem("e"), "");
  assert.equal(languageName("en"), "English");
  assert.equal(languageName("not a code"), "");
});

test("a subtitle is named after its video", () => {
  const none = { lang: "", forced: false, sdh: false };
  assert.equal(companionName(PILOT, "whatever.SRT", none), "Example Show - S01E01 - Pilot.srt");
  assert.equal(
    companionName(PILOT, "x.srt", { lang: "en", forced: false, sdh: false }),
    "Example Show - S01E01 - Pilot.en.srt"
  );
  assert.equal(
    companionName(PILOT, "x.ass", { lang: "hin", forced: true, sdh: true }),
    "Example Show - S01E01 - Pilot.hin.forced.sdh.ass"
  );
  // A code that cannot be used is left out, not written into the name.
  assert.equal(
    companionName(FILM, "x.srt", { lang: "hi", forced: false, sdh: false }),
    "Example Film (2020).srt"
  );
});

test("an episode number is read in both spellings", () => {
  assert.equal(episodeMark("Example Show - S01E02 - Second.mkv"), "s1e2");
  assert.equal(episodeMark("example.show.s01.e02.720p.srt"), "s1e2");
  assert.equal(episodeMark("Example Show 1x02.srt"), "s1e2");
  assert.equal(episodeMark("Example Film (2020).mkv"), null);
  assert.equal(episodeMark("x264 1920x1080.srt"), null);
});

test("a chosen file is paired with the video it most likely belongs to", () => {
  const season = [PILOT, SECOND];
  assert.equal(matchVideo("Example Show - S01E02 - Second.en.srt", season), SECOND);
  assert.equal(matchVideo("example.show.s01e01.web.eng.srt", season), PILOT);
  assert.equal(matchVideo("subs.srt", season), null);
  assert.equal(matchVideo("example.show.s01e09.srt", season), null);
  assert.equal(matchVideo("subs.srt", [FILM]), FILM);
  assert.equal(matchVideo("subs.srt", []), null);
  // Two files for one episode: not a guess to make.
  assert.equal(matchVideo("s01e01.srt", [PILOT, "Example Show - S01E01 - Pilot (1).mkv"]), null);
});

test("Jellyfin attaches only what starts with the video's name", () => {
  assert.equal(goesWith("Example Show - S01E01 - Pilot.en.srt", [PILOT]), true);
  assert.equal(goesWith("example show - s01e01 - pilot.srt", [PILOT]), true);
  assert.equal(goesWith("Example Show - S01E01 - Pilot 2.srt", [PILOT]), false);
  assert.equal(goesWith("subs.srt", [PILOT]), false);
});
