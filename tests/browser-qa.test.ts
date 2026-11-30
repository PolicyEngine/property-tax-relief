import { expect, it, vi } from "vitest";
import { calculatorCheck } from "../scripts/calculator_check.mjs";

it(
  "reports the original selector error when the control snapshot hangs",
  { timeout: 4_000 },
  async () => {
    const message = "Household estimates link timed out";
    const error = new Error(message);
    const diagnosticScreenshot = "calculator-selector-diagnostic.png";
    const page = {
      on: vi.fn(),
      off: vi.fn(),
      getByLabel: () => ({}),
      getByRole: () => ({ click: vi.fn().mockRejectedValue(error) }),
      url: () => "http://127.0.0.1:3075/",
      evaluate: () => new Promise(() => {}),
      locator: () => ({ innerText: async () => "Household estimates" }),
      screenshot: vi.fn().mockResolvedValue(undefined),
    };

    await expect(calculatorCheck(page, { diagnosticScreenshot })).rejects.toBe(
      error,
    );
    const [originalMessage, diagnostic] = error.message.split(
      "\nCALCULATOR_SELECTOR_DIAGNOSTIC ",
    );
    expect(originalMessage).toBe(message);
    expect(JSON.parse(diagnostic)).toMatchObject({
      phase: "calculator navigation",
      controls: null,
      bodyText: "Household estimates",
      screenshot: diagnosticScreenshot,
      screenshotCaptured: true,
    });
    expect(page.on.mock.calls.map(([event]) => event)).toEqual([
      "pageerror",
      "requestfailed",
      "response",
    ]);
    expect(page.off.mock.calls).toEqual(page.on.mock.calls);
  },
);
