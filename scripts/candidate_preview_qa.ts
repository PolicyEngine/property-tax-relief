import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { createPolicyEngineApiClient } from "@policyengine/api-client";
import { buildHousehold, readModelResult } from "../lib/calculator";
import { loadCalculatorPrograms } from "../lib/calculatorData";
import {
  readValidationIdentity,
  sha256,
  type ValidationCase,
} from "./calculator_receipts";

type Fixture = ValidationCase & {
  expectedSupplemental?: { label: string; value: number }[];
};

const directory = process.env.PROPERTY_TAX_CANDIDATE_DIR;
assert(directory, "Set PROPERTY_TAX_CANDIDATE_DIR");
const casesFile = readFileSync("data/calculator/candidates/cases.json");
const metadataFile = readFileSync(join(directory, "runtime-metadata.json"));
const provenanceFile = readFileSync(
  join(directory, "model-source-provenance.json"),
);
const cases = JSON.parse(casesFile.toString("utf8")) as Fixture[];
const metadata = JSON.parse(metadataFile.toString("utf8"));
const { adapterSha256, apiClientSha256 } = readValidationIdentity();
const identity = {
  modelVersion: metadata.modelVersion,
  countrySourceSha256: metadata.countrySourceSha256,
  contractsSha256: sha256(
    readFileSync("data/calculator/candidates/contracts.json"),
  ),
  casesSha256: sha256(casesFile),
  metadataSha256: sha256(metadataFile),
  provenanceSha256: sha256(provenanceFile),
  adapterSha256,
  apiClientSha256,
  harnessSha256: sha256(readFileSync("scripts/candidate_preview_qa.ts")),
};
assert.match(identity.countrySourceSha256, /^[a-f0-9]{64}$/);
assert.equal(identity.contractsSha256, metadata.contractsSha256);

async function verifyActiveModel() {
  const reply = await fetch("http://127.0.0.1:3090/metadata", {
    signal: AbortSignal.timeout(10_000),
  });
  assert(reply.ok, "Local model metadata request failed");
  assert.deepEqual(await reply.json(), { status: "ok", result: metadata });
}

await verifyActiveModel();
const programs = loadCalculatorPrograms({ includeCandidates: true }).filter(
  ({ runtime }) => runtime === "candidate",
);
assert(programs.length > 0, "Set PROPERTY_TAX_CANDIDATE_DIR");
assert.equal(new Set(cases.map(({ id }) => id)).size, cases.length);
assert.deepEqual(
  [...new Set(cases.map(({ programId }) => programId))].sort(),
  programs.map(({ id }) => id).sort(),
);

const client = createPolicyEngineApiClient({
  baseUrl: "http://127.0.0.1:3085/__candidate",
});
const rows = [];
for (const fixture of cases) {
  const program = programs.find(({ id }) => id === fixture.programId)!;
  const household = buildHousehold(program, fixture.inputs);
  const request = { country: "us" as const, household };
  const payload = await client.calculateHousehold(request, {
    signal: AbortSignal.timeout(120_000),
  });
  const result = readModelResult(program, payload);
  if (program.kind === "assessed-value-exemption") {
    // Verify the country test's cent tolerance and the preview's whole-dollar display.
    assert(Math.abs(result.value - fixture.expectedValue) <= 0.01, fixture.id);
    assert.equal(Math.round(result.value), Math.round(fixture.expectedValue));
  } else {
    assert.equal(result.value, fixture.expectedValue, fixture.id);
  }
  assert.deepEqual(
    result.supplemental,
    fixture.expectedSupplemental,
    fixture.id,
  );
  rows.push({
    id: fixture.id,
    programId: program.id,
    source: fixture.source,
    sourceLocation: fixture.sourceLocation,
    expectedValue: fixture.expectedValue,
    request,
    value: result.value,
    supplemental: result.supplemental,
  });
}
await verifyActiveModel();
console.log(
  JSON.stringify(
    { evidence: "local-candidate", identity, cases: rows },
    null,
    2,
  ),
);
