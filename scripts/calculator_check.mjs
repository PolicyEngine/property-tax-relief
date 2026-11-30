export async function calculatorCheck(page, options) {
  const clientPageErrors = [];
  const failedAssetUrls = [];
  const failedAssetResponses = [];
  function diagnosticUrl(value) {
    try {
      const url = new URL(value);
      if (
        !["https://www.policyengine.org", "http://127.0.0.1:3075"].includes(
          url.origin,
        ) ||
        url.username ||
        url.password ||
        ![
          "/us/rent-and-property-taxes",
          "/_zones/property-tax-relief/_next/",
          "/_next/",
        ].some((prefix) => url.pathname.startsWith(prefix))
      )
        return null;
      return (url.origin + url.pathname).slice(0, 2048);
    } catch {
      return null;
    }
  }
  function diagnosticText(value, limit) {
    return String(value)
      .replace(
        /https?:\/\/[^\s"'<>]+/g,
        (url) => diagnosticUrl(url) ?? "[other URL]",
      )
      .slice(0, limit);
  }
  const onPageError = (error) => {
    if (clientPageErrors.length < 10)
      clientPageErrors.push(diagnosticText(error.message, 1000));
  };
  const onRequestFailed = (request) => {
    if (
      !["script", "stylesheet", "font", "image"].includes(
        request.resourceType(),
      )
    )
      return;
    const url = diagnosticUrl(request.url());
    if (url && failedAssetUrls.length < 15 && !failedAssetUrls.includes(url))
      failedAssetUrls.push(url);
  };
  const onResponse = (response) => {
    if (
      response.status() < 400 ||
      !["script", "stylesheet", "font", "image"].includes(
        response.request().resourceType(),
      )
    )
      return;
    const url = diagnosticUrl(response.url());
    if (url && failedAssetResponses.length < 15)
      failedAssetResponses.push({ url, status: response.status() });
  };
  page.on("pageerror", onPageError);
  page.on("requestfailed", onRequestFailed);
  page.on("response", onResponse);
  let diagnosticPhase = "calculator navigation";
  async function assertResultInViewport(text) {
    await page.waitForFunction(
      (amount) => {
        const result = document
          .getElementById("estimate-heading")
          ?.closest("aside");
        const element = [...(result?.querySelectorAll("p") ?? [])].find(
          (paragraph) => paragraph.textContent.trim() === amount,
        );
        if (!element) return false;
        const headerEdges = [...document.querySelectorAll("body *")].flatMap(
          (element) => {
            const style = getComputedStyle(element);
            const box = element.getBoundingClientRect();
            return ["sticky", "fixed"].includes(style.position) &&
              style.top === "0px" &&
              box.top <= 1 &&
              box.bottom > 0 &&
              box.width >= document.documentElement.clientWidth - 1
              ? [box.bottom]
              : [];
          },
        );
        if (!headerEdges.length) return false;
        const headerBottom = Math.max(...headerEdges);
        const box = element.getBoundingClientRect();
        return (
          box.height > 0 &&
          box.top >= headerBottom &&
          box.bottom <= innerHeight &&
          box.left >= 0 &&
          box.right <= innerWidth
        );
      },
      text,
      { timeout: 5_000 },
    );
  }

  async function screenshotFromTop(path) {
    await page.evaluate(() =>
      window.scrollTo({ top: 0, left: 0, behavior: "instant" }),
    );
    await page.waitForFunction(() => scrollY === 0);
    await page.evaluate(
      () =>
        new Promise((done) =>
          requestAnimationFrame(() => requestAnimationFrame(done)),
        ),
    );
    await page.screenshot({ path, fullPage: true });
  }

  const state = page.getByLabel("State or District of Columbia", {
    exact: true,
  });
  try {
    await page
      .getByRole("link", { name: "Household estimates", exact: true })
      .click();
    await page
      .getByRole("heading", { name: "Household estimates", exact: true })
      .waitFor();
    diagnosticPhase = "state choices";
    await state.waitFor();
    await state.locator('option[value="WY"]').waitFor({ state: "attached" });
    const choices = await state
      .locator("option")
      .evaluateAll(
        (options) => options.filter((option) => option.value).length,
      );
    if (choices !== 51)
      throw new Error(
        `Calculator must retain all 51 jurisdictions; found ${choices}`,
      );

    diagnosticPhase = "TX state selection";
    await state.selectOption("TX");
    diagnosticPhase = "Program selector after TX";
    await page
      .getByLabel("Program", { exact: true })
      .selectOption({ index: 1 });
  } catch (error) {
    let controlsTimer;
    const diagnostic = {
      kind: "CALCULATOR_SELECTOR_FAILURE",
      phase: diagnosticPhase,
      pageUrl: diagnosticUrl(page.url()),
      clientPageErrors,
      failedAssetUrls,
      failedAssetResponses,
      controls: await Promise.race([
        page
          .evaluate(() => ({
            selectCount: document.querySelectorAll("select").length,
            selects: [...document.querySelectorAll("select")]
              .slice(0, 10)
              .map((select) => ({
                id: select.id.slice(0, 200),
                value: select.value.slice(0, 200),
                optionCount: select.options.length,
                selectedOptionCount: select.selectedOptions.length,
              })),
          }))
          .catch(() => null),
        new Promise((resolve) => {
          controlsTimer = setTimeout(() => resolve(null), 2_000);
        }),
      ]).finally(() => clearTimeout(controlsTimer)),
      bodyText: diagnosticText(
        await page
          .locator("body")
          .innerText({ timeout: 2000 })
          .catch(() => "[body unavailable]"),
        8000,
      ),
      screenshot: options.diagnosticScreenshot,
      screenshotCaptured: false,
    };
    try {
      await page.screenshot({
        path: options.diagnosticScreenshot,
        fullPage: true,
        timeout: 5000,
      });
      diagnostic.screenshotCaptured = true;
    } catch (screenshotError) {
      diagnostic.screenshotError = diagnosticText(
        screenshotError.message,
        1000,
      );
    }
    // The existing CLI prints this error JSON; preserve the original timeout failure.
    error.message +=
      "\nCALCULATOR_SELECTOR_DIAGNOSTIC " + JSON.stringify(diagnostic);
    throw error;
  } finally {
    page.off("pageerror", onPageError);
    page.off("requestfailed", onRequestFailed);
    page.off("response", onResponse);
  }
  await page
    .getByRole("heading", { name: "Calculation unavailable", exact: true })
    .waitFor();
  if (await page.getByText(/^\$0(?:\.00)?$/).count())
    throw new Error("Unavailable is not a zero result");

  await state.selectOption("IN");
  await page
    .getByLabel("Program", { exact: true })
    .selectOption("in-renters-income-tax-deduction");
  const rent = page.getByLabel("Qualified annual rent paid", { exact: true });
  const calculate = page.getByRole("button", {
    name: "Calculate estimate",
    exact: true,
  });
  await calculate.click();
  await page
    .getByRole("alert")
    .getByRole("heading", { name: "Check the calculation", exact: true })
    .waitFor();
  if ((await rent.inputValue()) !== "")
    throw new Error("Missing rent must remain blank");
  await rent.fill("3400");
  await calculate.click();
  await page
    .getByText("$3,000.00", { exact: true })
    .waitFor({ timeout: options.responseTimeoutMs });
  await page
    .getByText("Deduction from taxable income", { exact: true })
    .waitFor();
  await assertResultInViewport("$3,000.00");
  await screenshotFromTop(options.screenshot);
  await rent.fill("1200");
  await page
    .getByText(
      "Previous estimate. Calculate again to use your current inputs.",
      { exact: true },
    )
    .waitFor();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await calculate.click();
  await page
    .getByText("$1,200.00", { exact: true })
    .waitFor({ timeout: options.responseTimeoutMs });
  await assertResultInViewport("$1,200.00");
  if (
    !(await page
      .getByRole("button", { name: "Estimate up to date", exact: true })
      .isDisabled())
  )
    throw new Error("Unchanged inputs must not recalculate");
  if (
    await page.evaluate(
      () => document.documentElement.scrollWidth > innerWidth + 1,
    )
  )
    throw new Error("Calculator mobile layout overflows");
  await screenshotFromTop(options.mobileScreenshot);
  await state.selectOption("HI");
  await page
    .getByLabel("Program", { exact: true })
    .selectOption("hi-low-income-household-renters-credit");
  await page
    .getByRole("heading", { name: "Calculation unavailable", exact: true })
    .waitFor();
  await page
    .getByText(
      "This preview cannot evaluate whether another taxpayer could claim you as a dependent.",
      { exact: true },
    )
    .waitFor();
  if (
    await page
      .getByRole("complementary", { name: "Model estimate", exact: true })
      .getByText(/^\$[\d,]+(?:\.\d{2})?$/)
      .count()
  )
    throw new Error("A held program must clear the prior monetary estimate");
  if (
    await page
      .getByRole("button", { name: "Calculate estimate", exact: true })
      .count()
  )
    throw new Error("A held program must not offer a calculation");
  await page
    .getByRole("link", {
      name: "2025 N-11 instructions, Schedule X Part I, line 3",
      exact: true,
    })
    .waitFor();
  await screenshotFromTop(options.holdScreenshot);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.emulateMedia({ reducedMotion: "no-preference" });
}
