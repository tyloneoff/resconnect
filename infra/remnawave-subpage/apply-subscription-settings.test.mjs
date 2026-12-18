import assert from "node:assert/strict";
import test from "node:test";

import {
  EXPECTED_CUSTOM_REMARKS,
  HAPP_ANNOUNCE,
  SUPPORT_URL,
  assertUpdatedSettings,
  buildDesiredSettings,
} from "./apply-subscription-settings.mjs";

const UUID = "00000000-0000-0000-0000-000000000001";

function expectedRemarks() {
  return Object.fromEntries(
    Object.entries(EXPECTED_CUSTOM_REMARKS).map(([key, lines]) => [key, [...lines]]),
  );
}

test("builds the legacy Remnawave 2.7 settings shape", () => {
  const { desired, variant } = buildDesiredSettings({
    uuid: UUID,
    supportLink: "https://t.me/old_support",
    customResponseHeaders: { "profile-title": "RES Connect" },
    customRemarks: { futureRemark: ["keep me"] },
  });

  assert.equal(variant, "legacy");
  assert.equal(desired.supportLink, SUPPORT_URL);
  assert.equal(desired.happAnnounce, HAPP_ANNOUNCE);
  assert.ok(desired.happAnnounce.length <= 200);
  assert.equal(desired.isShowCustomRemarks, true);
  assert.deepEqual(desired.customRemarks, {
    futureRemark: ["keep me"],
    ...expectedRemarks(),
  });
  assert.equal(Object.hasOwn(desired, "customResponseHeaders"), false);
});

test("builds the modern Remnawave 3 settings shape and preserves response headers", () => {
  const { desired, variant } = buildDesiredSettings({
    uuid: UUID,
    customResponseHeaders: {
      "profile-title": "RES Connect",
      "support-url": "https://t.me/old_support",
    },
    customRemarks: {},
  });

  assert.equal(variant, "modern");
  assert.equal(desired.isShowCustomRemarks, true);
  assert.deepEqual(desired.customResponseHeaders, {
    "profile-title": "RES Connect",
    "support-url": SUPPORT_URL,
  });
  assert.deepEqual(desired.customRemarks, expectedRemarks());
  assert.equal(Object.hasOwn(desired, "supportLink"), false);
  assert.equal(Object.hasOwn(desired, "happAnnounce"), false);
});

test("accepts a complete legacy PATCH response", () => {
  const updated = {
    uuid: UUID,
    isShowCustomRemarks: true,
    supportLink: SUPPORT_URL,
    happAnnounce: HAPP_ANNOUNCE,
    customRemarks: expectedRemarks(),
  };

  assert.equal(assertUpdatedSettings(updated, "legacy"), updated);
});

test("accepts a complete modern PATCH response", () => {
  const updated = {
    uuid: UUID,
    isShowCustomRemarks: true,
    customResponseHeaders: { "support-url": SUPPORT_URL },
    customRemarks: expectedRemarks(),
  };

  assert.equal(assertUpdatedSettings(updated, "modern"), updated);
});

test("rejects a PATCH response that leaves remarks hidden", () => {
  assert.throws(
    () => assertUpdatedSettings({
      isShowCustomRemarks: false,
      supportLink: SUPPORT_URL,
      happAnnounce: HAPP_ANNOUNCE,
      customRemarks: expectedRemarks(),
    }, "legacy"),
    /custom remarks are not visible/,
  );
});

test("rejects a PATCH response with an outdated support URL", () => {
  assert.throws(
    () => assertUpdatedSettings({
      isShowCustomRemarks: true,
      customResponseHeaders: { "support-url": "https://t.me/old_support" },
      customRemarks: expectedRemarks(),
    }, "modern"),
    /customResponseHeaders\.support-url/,
  );
});

test("rejects a PATCH response with a changed required remark", () => {
  const remarks = expectedRemarks();
  remarks.disabledUsers = ["wrong"];

  assert.throws(
    () => assertUpdatedSettings({
      isShowCustomRemarks: true,
      supportLink: SUPPORT_URL,
      happAnnounce: HAPP_ANNOUNCE,
      customRemarks: remarks,
    }, "legacy"),
    /customRemarks\.disabledUsers/,
  );
});
