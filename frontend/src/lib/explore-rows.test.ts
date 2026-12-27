import assert from "node:assert/strict";
import { test } from "node:test";
import { folderHere, rehearsedOperation } from "./explore-rows.ts";

test("a dry run rehearses Download while a picked file is missing", () => {
  assert.equal(rehearsedOperation([{ label: "MISSING" }]), "download");
  assert.equal(rehearsedOperation([{ label: "IN_SYNC" }, { label: "MISSING" }]), "download");
});

test("with every picked file here already, it rehearses Replace", () => {
  assert.equal(rehearsedOperation([{ label: "UPGRADED" }]), "replace");
  assert.equal(rehearsedOperation([{ label: "IN_SYNC" }, { label: "NESTED" }]), "replace");
});

test("a title keeps the folder it has here", () => {
  assert.equal(
    folderHere({ name: "Example Show (2019)", local_name: "Example Show" }),
    "Example Show"
  );
  // A result saved before the folder was sent.
  assert.equal(folderHere({ name: "Example Show (2019)" }), "Example Show (2019)");
});
