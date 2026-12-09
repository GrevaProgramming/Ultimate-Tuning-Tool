import { expect, test } from "@playwright/test";

test.describe("Ultimate Tuning Tool E2E (Steps 00-10 + Resilience)", () => {
  test("bootstrap error banner recovers cleanly on Retry Connection", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    let interceptSessions = true;
    await page.route("**/api/sessions", async (route) => {
      if (interceptSessions && route.request().method() === "GET") {
        await route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Simulated startup database outage" }),
        });
        return;
      }
      await route.continue();
    });

    await page.goto("/");
    await expect(page.getByText("Could not load your vehicle tunes:")).toBeVisible();
    await expect(page.getByRole("button", { name: "Retry Connection" })).toBeVisible();

    interceptSessions = false;
    await page.getByRole("button", { name: "Retry Connection" }).click();

    await expect(page.getByRole("dialog", { name: "Select Tuning Mode" })).toBeVisible();
    expect(pageErrors).toEqual([]);
  });

  test("ErrorBoundary renders Display Recovery UI when a component throws during render", async ({ page }) => {
    let reportedClientError: Record<string, unknown> | null = null;
    await page.route("**/api/internal/diag/client-error", async (route) => {
      try {
        reportedClientError = route.request().postDataJSON() as Record<string, unknown>;
      } catch {
        reportedClientError = { raw: route.request().postData() };
      }
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ recorded: true }),
      });
    });

    await page.route("**/api/sessions", async (route) => {
      if (route.request().method() === "GET") {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify([
            {
              session_id: "corrupt-e2e",
              name: "Corrupt",
              vehicle: "Test",
              current_step: 0,
              channels: null,
              completed_steps: null,
              dirty_steps: null,
              gain_staging: null,
            },
          ]),
        });
        return;
      }
      await route.continue();
    });

    await page.goto("/");
    const alert = page.getByRole("alert");
    await expect(alert).toBeVisible();
    await expect(alert.getByText("Display Recovery")).toBeVisible();
    await expect(alert.getByText("Something in this view tripped up — your saved car tune is safe.")).toBeVisible();
    await expect(alert.getByRole("button", { name: "Reload App" })).toBeVisible();
    await expect(alert.getByText("Technical Details")).toBeVisible();
    await expect.poll(() => reportedClientError?.kind).toBe("react_error_boundary");
  });

  test("complete Fresh Mode flow across Steps 00 through 10 with zero console/page errors", async ({ page }) => {
    const pageErrors: string[] = [];
    const consoleErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));
    page.on("console", (msg) => {
      if (msg.type() === "error") {
        consoleErrors.push(msg.text());
      }
    });

    await page.goto("/");

    const openStepAccordion = async (titlePattern: RegExp) => {
      const details = page.locator("details.step-accordion").filter({
        has: page.locator(":scope > summary", { hasText: titlePattern }),
      });
      await expect(details).toBeVisible();
      if ((await details.getAttribute("open")) === null) {
        await details.locator(":scope > summary").click();
      }
    };

    // LaunchModeModal: Fresh Tune
    const launchDialog = page.getByRole("dialog", { name: "Select Tuning Mode" });
    await expect(launchDialog).toBeVisible();
    await launchDialog.getByRole("button", { name: /Fresh Tune/i }).click();
    await expect(launchDialog).toBeHidden();

    // Step 00: Gain Staging
    await expect(page.getByRole("heading", { name: /Gain Staging & Test Tones/i })).toBeVisible();
    await openStepAccordion(/^2\./);
    await page.getByLabel("I have set conservative starter HPFs in my DSP").check();
    await page.getByLabel(/1\. Source \/ Head Unit/i).check();
    await page.getByLabel(/2\. DSP input & output clip indicators clear/i).check();
    await page.getByLabel(/3\. All amplifier gains set below clipping/i).check();
    await page.getByRole("button", { name: "Save & Continue →" }).click();

    // StepSaveModal: opt out of repeated transition prompts for smooth E2E walkthrough
    const saveDialog = page.getByRole("dialog", { name: "Save Progress Check" });
    await expect(saveDialog).toBeVisible();
    await saveDialog.getByLabel("Don't ask again this session").check();
    await saveDialog.getByRole("button", { name: /Continue Without Saving/i }).click();
    await expect(saveDialog).toBeHidden();

    // Step 01: Setup (REW, Mic & Topology)
    await expect(page.getByRole("heading", { name: /Setup: REW, Mic & Topology/i })).toBeVisible();
    await openStepAccordion(/^2\./);
    await expect(page.getByText(/REW Active Audio Devices/i)).toBeVisible();
    await page.getByRole("button", { name: "Save & Continue →" }).click();

    // Step 02: Ambient Floor & Raw MMM
    await expect(page.getByRole("heading", { name: /Ambient Floor & Raw MMM/i })).toBeVisible();
    await openStepAccordion(/^2\./);
    await page.getByRole("button", { name: "Capture Baseline" }).click();
    await expect(page.getByRole("button", { name: "Re-capture Floor" })).toBeVisible();

    const firstRawBtn = page.getByRole("button", { name: "Capture Raw MMM" }).first();
    await firstRawBtn.click();
    const muteDialog = page.getByRole("dialog", { name: "Did you mute all other speakers?" });
    await expect(muteDialog).toBeVisible();
    await muteDialog.getByLabel("Don't ask again this session").check();
    await muteDialog.getByRole("button", { name: "Yes", exact: true }).click();
    await expect(muteDialog).toBeHidden();
    await expect(page.getByRole("button", { name: "Capturing..." })).toHaveCount(0);

    while ((await page.getByRole("button", { name: "Capture Raw MMM", exact: true }).count()) > 0) {
      await page.getByRole("button", { name: "Capture Raw MMM", exact: true }).first().click();
      await expect(page.getByRole("button", { name: "Capturing..." })).toHaveCount(0);
    }
    await page.getByRole("button", { name: "Continue to Step 3 →" }).click();

    // Step 03: Near-Field THD & Lower Crossovers
    await expect(page.getByRole("heading", { name: /Near-Field THD & Lower Crossovers/i })).toBeVisible();
    await openStepAccordion(/^2\./);
    while ((await page.getByRole("button", { name: "Measure Near-Field", exact: true }).count()) > 0) {
      await page.getByRole("button", { name: "Measure Near-Field", exact: true }).first().click();
      await expect(page.getByRole("button", { name: "Measuring..." })).toHaveCount(0);
    }
    await page.getByRole("button", { name: "Solve Lower Crossovers" }).click();
    await expect(page.getByText(/THD spike/i).first()).toBeVisible();
    await page.getByRole("button", { name: "Continue to Step 4 →" }).click();

    // Step 04: Ruler TA & Levels
    await expect(page.getByRole("heading", { name: /Ruler TA & Level Match/i })).toBeVisible();
    await openStepAccordion(/^2\./);
    await page.getByRole("button", { name: "Calculate Baseline Delays" }).click();
    await page.locator("summary", { hasText: "2. Level Set with Mic" }).click();
    await expect(page.getByRole("button", { name: "Measure Level (Mic)", exact: true }).first()).toBeVisible();
    while ((await page.getByRole("button", { name: "Measure Level (Mic)", exact: true }).count()) > 0) {
      await page.getByRole("button", { name: "Measure Level (Mic)", exact: true }).first().click();
      await expect(page.getByRole("button", { name: "Measuring..." })).toHaveCount(0);
    }
    await page.getByRole("button", { name: "Calculate Exact Level Trims" }).click();
    await expect(page.getByText(/dB SPL/i).first()).toBeVisible();
    await page.getByRole("button", { name: "Continue to Step 5 →" }).click();

    // Step 05: Impulse TA
    await expect(page.getByRole("heading", { name: /2-Pass Impulse Time Alignment/i })).toBeVisible();
    await openStepAccordion(/^2\./);
    while ((await page.getByRole("button", { name: "Sweep Pass 1", exact: true }).count()) > 0) {
      await page.getByRole("button", { name: "Sweep Pass 1", exact: true }).first().click();
      await expect(page.getByRole("button", { name: "Sweeping..." })).toHaveCount(0);
    }
    await page.getByRole("button", { name: "Calculate Pass 1 Deltas" }).click();
    await expect(page.getByText(/Base .* ms/i).first()).toBeVisible();
    await page.getByRole("button", { name: "Continue to Step 6 →" }).click();

    // Step 06: Target Curve & Upper Crossovers (LPF)
    await expect(page.getByRole("heading", { name: /Target Curve & Low-Pass Solver/i })).toBeVisible();
    await openStepAccordion(/^2\./);
    while ((await page.getByRole("button", { name: "Capture MMM", exact: true }).count()) > 0) {
      await page.getByRole("button", { name: "Capture MMM", exact: true }).first().click();
      await expect(page.getByRole("button", { name: "Capturing..." })).toHaveCount(0);
    }
    await page.getByRole("button", { name: "Solve Upper Crossovers (LPF)" }).click();
    await expect(page.getByText(/LPF \d+ Hz/i).first()).toBeVisible();
    await page.getByRole("button", { name: "Continue to Step 7 →" }).click();

    // Step 07: Multi-Average Unsmoothed EQ
    await expect(page.getByRole("heading", { name: /Unsmoothed-Aware EQ Engine/i })).toBeVisible();
    await openStepAccordion(/^2\./);
    const addAvgButtons = page.getByRole("button", { name: /\+ Add Avg \(2\)/i });
    while ((await addAvgButtons.count()) > 0) {
      await addAvgButtons.first().click();
      await expect(page.getByRole("button", { name: "Capturing..." })).toHaveCount(0);
    }

    await page.getByRole("button", { name: /Solve All Measured Channels/i }).click();
    const dipDialog = page.getByRole("dialog", { name: "Center Image Recommendation: Match Left & Right?" });
    if (await dipDialog.isVisible().catch(() => false)) {
      await dipDialog.getByRole("button", { name: "No, Don't Compensate" }).click();
      await expect(dipDialog).toBeHidden();
    }
    await expect(page.getByText(/Solved EQ for/i)).toBeVisible();
    await expect(page.getByText("Helix .afpx")).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Helix REQ .txt" })).toBeVisible();
    await expect(page.getByRole("button", { name: "EqAPO .txt" })).toBeVisible();
    await page.getByRole("button", { name: /Continue to Step 8/i }).click();

    // Step 08: Phase Alignment & Sub-to-Midbass Wizard
    await expect(page.getByRole("heading", { name: /Post-EQ Phase Alignment/i })).toBeVisible();
    await openStepAccordion(/^2\./);
    while ((await page.getByRole("button", { name: "Measure Phase", exact: true }).count()) > 0) {
      await page.getByRole("button", { name: "Measure Phase", exact: true }).first().click();
      await expect(page.getByRole("button", { name: "Measuring..." })).toHaveCount(0);
    }
    await page.getByRole("button", { name: "Solve Phase Alignment" }).click();
    await expect(page.getByText("Detailed Phase Guidance")).toBeVisible();

    // Sub-to-Midbass Wizard: run 2 trials then Apply & Lock
    await page.getByRole("button", { name: "Measure Midbass + Sub Combined" }).click();
    await expect(page.getByRole("button", { name: "Measuring Combined..." })).toHaveCount(0);
    await page.getByRole("button", { name: "Measure Midbass + Sub Combined" }).click();
    await expect(page.getByRole("button", { name: "Measuring Combined..." })).toHaveCount(0);
    await page.getByRole("button", { name: "Apply & Lock Sub Alignment" }).click();
    await expect(page.getByRole("button", { name: "Locking..." })).toHaveCount(0);
    await page.getByRole("button", { name: /Continue to Step 9/i }).click();

    // Step 09: Optional APF
    await expect(page.getByRole("heading", { name: /All-Pass Filters \(Optional\)/i })).toBeVisible();
    await openStepAccordion(/^2\./);
    await page.getByRole("button", { name: "Optimize All-Pass Filters" }).click();
    await expect(page.getByRole("button", { name: "Optimizing..." })).toHaveCount(0);
    await page.getByRole("button", { name: "Continue to Step 10 →" }).click();

    // Step 10: Verification & Export Hub
    await expect(page.getByRole("heading", { name: /Verification.*Export Hub/i })).toBeVisible();
    await openStepAccordion(/^3\. Verify & Export/i);
    await page.getByRole("button", { name: "Run Verification MMM" }).click();
    await expect(page.getByText(/(VERIFIED PASS|Needs Attention) · RMS/i)).toBeVisible();

    const exportHref = await page.getByRole("link", { name: "Download All Formats (.zip)" }).getAttribute("href");
    expect(exportHref).toBeTruthy();
    const zipResp = await page.request.get(exportHref!);
    expect(zipResp.status()).toBe(200);
    expect(zipResp.headers()["content-type"]).toContain("application/zip");

    expect(pageErrors).toEqual([]);
    expect(consoleErrors).toEqual([]);
  });

  test("Step 7 L/R dip-mirroring modal renders and resolves on click", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await page.goto("/");

    const launchDialog = page.getByRole("dialog", { name: "Select Tuning Mode" });
    await expect(launchDialog).toBeVisible();
    await launchDialog.getByRole("button", { name: /Fresh Tune/i }).click();
    await expect(launchDialog).toBeHidden();

    // Jump to Step 07 via sidebar navigation
    await page.locator("nav.step-nav button.step-btn", { hasText: /Unsmoothed EQ/i }).click();
    const saveDialog = page.getByRole("dialog", { name: "Save Progress Check" });
    if (await saveDialog.isVisible().catch(() => false)) {
      await saveDialog.getByRole("button", { name: /Continue Without Saving/i }).click();
    }
    await expect(page.getByRole("heading", { name: /Unsmoothed-Aware EQ Engine/i })).toBeVisible();

    let capturedApplyPayload: Record<string, unknown> | null = null;
    const baseSession = await (await page.request.get("/api/sessions")).json().then((arr) => arr[0]);

    const mockOffer = {
      pair_key: "midbass",
      weaker_channel_id: "FL_Midbass",
      weaker_channel_label: "Front Left Midbass",
      stronger_channel_id: "FR_Midbass",
      stronger_channel_label: "Front Right Midbass",
      center_hz: 300,
      asymmetry_db: 6.8,
      proposed_cut_db: -5.0,
      proposed_q: 1.8,
      summary:
        "Your Front Left Midbass has a -6.8 dB cabin dip around 300 Hz that EQ can't safely boost. Gently cutting Front Right Midbass by -5.0 dB here will keep vocals centered instead of pulling toward Front Right Midbass.",
    };

    const dummyFreqs = [80, 150, 300, 600, 1200, 2400];
    const dummyDb = [78, 79, 73, 80, 80, 79];

    await page.route("**/api/sessions/*/solve/eq-all", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          results: [
            {
              channel_id: "FL_Midbass",
              target_curve_id: baseSession.selected_target_curve_id,
              max_boost_db: 4.5,
              frequencies_hz: dummyFreqs,
              raw_db: dummyDb,
              smoothed_db: dummyDb,
              target_db: [80, 80, 80, 80, 80, 80],
              predicted_db: dummyDb,
              null_masks: [],
              reflection_spikes: [],
              bands: [],
              dsp_card: {
                title: "Front Left Midbass",
                channel_id: "FL_Midbass",
                warning_banner: null,
                rows: [],
                copy_text: "",
              },
              session: baseSession,
              traces_averaged: 1,
              target_shift_db: 0,
              low_end_capped: true,
              lr_dip_compensation_offer: mockOffer,
              warnings: [],
            },
            {
              channel_id: "FR_Midbass",
              target_curve_id: baseSession.selected_target_curve_id,
              max_boost_db: 4.5,
              frequencies_hz: dummyFreqs,
              raw_db: [80, 80, 80, 80, 80, 80],
              smoothed_db: [80, 80, 80, 80, 80, 80],
              target_db: [80, 80, 80, 80, 80, 80],
              predicted_db: [80, 80, 80, 80, 80, 80],
              null_masks: [],
              reflection_spikes: [],
              bands: [],
              dsp_card: {
                title: "Front Right Midbass",
                channel_id: "FR_Midbass",
                warning_banner: null,
                rows: [],
                copy_text: "",
              },
              session: baseSession,
              traces_averaged: 1,
              target_shift_db: 0,
              low_end_capped: true,
              lr_dip_compensation_offer: mockOffer,
              warnings: [],
            },
          ],
          solved_channel_ids: ["FL_Midbass", "FR_Midbass"],
          skipped_channel_ids: [],
          target_shift_db: 0,
          lr_dip_compensation_offers: { midbass: mockOffer },
          warnings: [],
          session: baseSession,
        }),
      });
    });

    await page.route("**/api/sessions/*/eq/mirror-dip", async (route) => {
      const reqBody = route.request().postDataJSON() as Record<string, unknown>;
      capturedApplyPayload = reqBody;
      const isUndo = Boolean(reqBody.undo);
      const isApply = Boolean(reqBody.apply) && !isUndo;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          pair_key: "midbass",
          status: isUndo ? "undone" : isApply ? "applied" : "dismissed",
          stronger_channel_id: "FR_Midbass",
          bands: isApply
            ? [
                {
                  freq_hz: 300,
                  gain_db: -5.0,
                  q: 1.8,
                  role: "lr_mirror_cut",
                  notes: "Guided L/R mirror cut",
                },
              ]
            : [],
          frequencies_hz: dummyFreqs,
          predicted_db: isApply ? [80, 79.5, 75.0, 79.5, 80, 80] : [80, 80, 80, 80, 80, 80],
          dsp_card: {
            title: "Front Right Midbass",
            channel_id: "FR_Midbass",
            warning_banner: null,
            rows: [],
            copy_text: "",
          },
          headroom: null,
          session: baseSession,
        }),
      });
    });

    const step2Accordion = page.locator("details.step-accordion").filter({
      has: page.locator(":scope > summary", { hasText: /^2\./ }),
    });
    if ((await step2Accordion.getAttribute("open")) === null) {
      await step2Accordion.locator(":scope > summary").click();
    }

    await page.getByRole("button", { name: /Solve All Measured Channels/i }).click();

    const dipDialog = page.getByRole("dialog", {
      name: "Center Image Recommendation: Match Left & Right?",
    });
    await expect(dipDialog).toBeVisible();
    await expect(dipDialog.getByText(/-6\.8 dB cabin dip around 300 Hz/i)).toBeVisible();
    await expect(dipDialog.getByRole("button", { name: "No, Don't Compensate" })).toBeVisible();

    await dipDialog.getByRole("button", { name: "Yes, Compensate (Recommended)" }).click();
    await expect(dipDialog).toBeHidden();
    expect(capturedApplyPayload).toMatchObject({ pair_key: "midbass", apply: true });

    await expect(page.getByText(/Center-Image Mirror Cut Active:/i)).toBeVisible();
    const undoBtn = page.getByRole("button", { name: "Undo", exact: true });
    await expect(undoBtn).toBeVisible();
    await undoBtn.click();
    await expect(page.getByText(/Center-Image Mirror Cut Active:/i)).toHaveCount(0);
    expect(capturedApplyPayload).toMatchObject({ pair_key: "midbass", apply: false, undo: true });

    expect(pageErrors).toEqual([]);
  });
});
