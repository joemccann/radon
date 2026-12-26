/**
 * Unit tests: the descriptive latent crowding line under the Gate-3 banner.
 * Mirrors `scripts/latent_crowding.py:report`. Pure, no DOM.
 */

import { describe, expect, it } from "vitest";
import { latentCrowdingLine, type LatentCrowdingReport } from "@/lib/correlationRiskBanner";

const MEASURED: LatentCrowdingReport = {
  status: "ok",
  returns: 63,
  min_names: 4,
  included: ["A", "B", "C", "D", "E"],
  excluded: {},
  known_exposure_coverage: 1,
  overlap: 0.4249,
  correlation: 0.3051,
};

describe("latentCrowdingLine", () => {
  it("is absent without a report", () => {
    expect(latentCrowdingLine(null)).toBeNull();
    expect(latentCrowdingLine(undefined)).toBeNull();
  });

  it("states overlap beside correlation with the window and coverage", () => {
    expect(latentCrowdingLine(MEASURED)).toBe(
      "Latent overlap 0.42 vs correlation 0.31 across 5 names, 63 sessions, 100% of gross exposure measured.",
    );
  });

  it("keeps a partial read's coverage visible", () => {
    const line = latentCrowdingLine({
      ...MEASURED,
      status: "partial",
      included: ["A", "B", "C", "D"],
      excluded: { E: "missing_or_invalid_close" },
      known_exposure_coverage: 0.8,
    });
    expect(line).toContain("across 4 names");
    expect(line).toContain("80% of gross exposure measured");
  });

  it("names the shortfall instead of a score when the book is too thin", () => {
    expect(
      latentCrowdingLine({
        status: "insufficient_data",
        returns: 63,
        min_names: 4,
        included: ["SPCX"],
        excluded: { SLV: "missing_or_invalid_close", TQQQ: "missing_or_invalid_close" },
        known_exposure_coverage: 0.2525,
      }),
    ).toBe("Latent overlap unmeasured: 1 of 3 names has 63 complete sessions; at least 4 are required.");
  });

  it("never prints a score that is not a finite number", () => {
    expect(latentCrowdingLine({ ...MEASURED, overlap: Number.NaN })).toBeNull();
    expect(latentCrowdingLine({ ...MEASURED, correlation: undefined })).toBeNull();
    expect(latentCrowdingLine({ status: "snapshot_unavailable" })).toBeNull();
  });

  it("contains no em dash", () => {
    expect(latentCrowdingLine(MEASURED)).not.toMatch(/\u2014/);
  });
});
