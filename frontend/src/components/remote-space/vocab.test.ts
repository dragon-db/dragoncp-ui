import assert from "node:assert/strict";
import { test } from "node:test";
import {
  percentAfter,
  privacyLabel,
  privacyWords,
  seedingWords,
  smallPoster,
  torrentFacts,
  torrentRecord,
  trackerLabel,
  uploadingNow,
} from "./vocab.ts";

const GIB = 1024 ** 3;
const MIB = 1024 ** 2;

test("a torrent's facts read in one line, ending in what it is doing now", () => {
  assert.equal(
    torrentFacts({
      tracker: "alpha.example",
      tracker_name: "Alpha Tracker",
      ratio: 1.25,
      uploaded_bytes: 37 * GIB,
      seeding_seconds: 12 * 86400 + 4 * 3600,
      seeding: "stopped",
      up_speed: 0,
    }),
    "Alpha Tracker · ratio 1.25 · uploaded 37 GiB · seeded 12 d 4 h · Stopped, not seeding"
  );
});

test("the seeding time is left out when there is none", () => {
  const row = { tracker: "alpha.example", ratio: 0.5, uploaded_bytes: 2 * GIB };
  assert.equal(torrentRecord(row), "alpha.example · ratio 0.50 · uploaded 2.0 GiB");
  assert.equal(torrentRecord({ ...row, seeding_seconds: 0 }), torrentRecord(row));
  assert.equal(torrentRecord({ ...row, seeding_seconds: null }), torrentRecord(row));
  assert.equal(
    torrentRecord({ ...row, seeding_seconds: 90 * 60 }),
    "alpha.example · ratio 0.50 · uploaded 2.0 GiB · seeded 1 h 30 min"
  );
});

test("what qBittorrent does not know is left out, not shown as a figure", () => {
  // -1 is its answer when nothing was downloaded through it.
  assert.equal(torrentRecord({ tracker: "alpha.example", ratio: -1 }), "alpha.example");
  assert.equal(torrentRecord({ ratio: null, uploaded_bytes: null }), "");
  assert.equal(torrentFacts({}), "");
  assert.equal(torrentFacts({ seeding: "idle" }), "Seeding, nobody downloading");
});

test("the record alone leaves out what the torrent is doing now", () => {
  const row = { tracker_name: "Alpha Tracker", seeding: "active" as const, up_speed: 2 * MIB };
  assert.equal(torrentRecord(row), "Alpha Tracker");
  assert.equal(torrentFacts(row), "Alpha Tracker · Seeding now · 2.0 MiB/s");
});

test("seeding is put into words", () => {
  assert.equal(seedingWords({ seeding: "active", up_speed: 1.2 * MIB }), "Seeding now · 1.2 MiB/s");
  assert.equal(seedingWords({ seeding: "idle", up_speed: 0 }), "Seeding, nobody downloading");
  assert.equal(seedingWords({ seeding: "stopped", up_speed: 0 }), "Stopped, not seeding");
  assert.equal(seedingWords({ seeding: null, up_speed: 0 }), "");
  // Still downloading, and already uploading what it has.
  assert.equal(seedingWords({ seeding: null, up_speed: 300 * 1024 }), "Uploading now · 300 KiB/s");
});

test("a row is marked as uploading when it seeds to someone or has a speed", () => {
  assert.equal(uploadingNow({ seeding: "active", up_speed: 0 }), true);
  assert.equal(uploadingNow({ seeding: null, up_speed: 10 }), true);
  assert.equal(uploadingNow({ seeding: "idle", up_speed: 0 }), false);
  assert.equal(uploadingNow({ seeding: "stopped" }), false);
  assert.equal(uploadingNow({}), false);
});

test("the tracker goes by Prowlarr's name, then by its site", () => {
  assert.equal(
    trackerLabel({ tracker: "alpha.example", tracker_name: "Alpha Tracker" }),
    "Alpha Tracker"
  );
  assert.equal(trackerLabel({ tracker: "alpha.example", tracker_name: "" }), "alpha.example");
  assert.equal(trackerLabel({}), "");
});

test("an unknown tracker type is never called public", () => {
  assert.equal(privacyLabel({ private: true }), "Private");
  assert.equal(privacyLabel({ private: false }), "Public");
  assert.equal(privacyLabel({ private: null }), "Tracker type not known");
});

test("the pop-ups say who calls a torrent private", () => {
  assert.equal(
    privacyWords({ private: true, privacy_by: "both", tracker_name: "Alpha Tracker" }),
    "Private. qBittorrent and Prowlarr both say so (Alpha Tracker)."
  );
  assert.equal(
    privacyWords({ private: true, privacy_by: "both", tracker_name: "" }),
    "Private. qBittorrent and Prowlarr both say so."
  );
  assert.equal(
    privacyWords({ private: true, privacy_by: "prowlarr", tracker_name: "Alpha Tracker" }),
    "Kept as private. Prowlarr lists Alpha Tracker as private, and qBittorrent does not."
  );
  assert.equal(
    privacyWords({ private: true, privacy_by: "prowlarr", tracker_name: "" }),
    "Kept as private. Prowlarr lists its tracker as private, and qBittorrent does not."
  );
  assert.equal(
    privacyWords({ private: true, privacy_by: "qbittorrent", tracker_name: "" }),
    "Private. qBittorrent says so; Prowlarr does not list this tracker."
  );
  assert.equal(
    privacyWords({ private: false, privacy_by: "", tracker_name: "Alpha Tracker" }),
    "Public. qBittorrent says so, and Prowlarr lists Alpha Tracker as public."
  );
  assert.equal(
    privacyWords({ private: false, privacy_by: "", tracker_name: "" }),
    "Public. qBittorrent says so; Prowlarr does not list this tracker."
  );
  assert.equal(
    privacyWords({ private: null, privacy_by: "", tracker_name: "" }),
    "Not known yet, so it is treated as private."
  );
});

test("a row asks the image host for its small poster", () => {
  assert.equal(smallPoster(""), "");
  assert.equal(
    smallPoster("https://image.tmdb.org/t/p/original/abc.jpg"),
    "https://image.tmdb.org/t/p/w154/abc.jpg"
  );
  assert.equal(
    smallPoster("https://artworks.thetvdb.com/banners/posters/123.jpg"),
    "https://artworks.thetvdb.com/banners/posters/123_t.jpg"
  );
  // Already the small one.
  assert.equal(
    smallPoster("https://artworks.thetvdb.com/banners/posters/123_t.jpg"),
    "https://artworks.thetvdb.com/banners/posters/123_t.jpg"
  );
  assert.equal(smallPoster("https://alpha.example/poster.png"), "https://alpha.example/poster.png");
});

test("how full the remote disk would be after a cleanup", () => {
  assert.equal(percentAfter(undefined, GIB), null);
  assert.equal(percentAfter({ used_bytes: null, total_bytes: 100 * GIB }, GIB), null);
  assert.equal(percentAfter({ used_bytes: 50 * GIB, total_bytes: 0 }, GIB), null);
  assert.equal(percentAfter({ used_bytes: 50 * GIB, total_bytes: 100 * GIB }, 10 * GIB), 40);
  // Freeing more than is used cannot go below empty.
  assert.equal(percentAfter({ used_bytes: 5 * GIB, total_bytes: 100 * GIB }, 10 * GIB), 0);
});
