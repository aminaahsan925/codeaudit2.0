import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { LazyMotion, MotionConfig, MotionGlobalConfig, domAnimation } from "motion/react";
import type { ReactElement } from "react";
import { beforeAll, describe, expect, it, vi } from "vitest";

import { ReportView } from "@/components/report-view";

import { makeFinding, makeReport, makeRun, PREVIOUS_RUN_ID, RUN_ID, SHARE_TOKEN } from "./fixtures";
import { renderWithQueryClient } from "./test-utils";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
}));

// The report animates in (verdict pop, row stagger). Run it under the same
// motion providers as the app, with animations jumping to their end state.
beforeAll(() => {
  MotionGlobalConfig.skipAnimations = true;
});

function renderReport(ui: ReactElement) {
  return renderWithQueryClient(
    <LazyMotion features={domAnimation} strict>
      <MotionConfig reducedMotion="user">{ui}</MotionConfig>
    </LazyMotion>,
  );
}

describe("ReportView", () => {
  it("renders verdict, score, counts, findings and actions", async () => {
    const user = userEvent.setup();
    renderReport(<ReportView report={makeReport()} />);

    expect(screen.getByRole("heading", { level: 1, name: "pocket-notes" })).toBeVisible();
    await waitFor(() => expect(screen.getByText("Fix first")).toBeVisible());
    expect(screen.getByText(VERDICT_SENTENCE)).toBeVisible();
    await waitFor(() => expect(screen.getByText("4.3")).toBeVisible());
    // "Critical" appears in the severity legend and on the finding's badge.
    expect(screen.getAllByText("Critical")).toHaveLength(2);
    expect(
      screen.getByRole("heading", {
        level: 3,
        name: "A secret value is written into your code",
      }),
    ).toBeVisible();
    expect(
      screen.getByText("Database admin key is shipped to the browser"),
    ).toBeVisible();
    expect(screen.getByText("1 problem, most serious first.", { exact: false })).toBeVisible();

    // Info tips on the verdict, the score, the severity and the CWE.
    expect(screen.getByRole("button", { name: "What is Verdict?" })).toBeVisible();
    expect(screen.getByRole("button", { name: "What is Risk score?" })).toBeVisible();
    expect(screen.getByRole("button", { name: "What is Critical severity?" })).toBeVisible();
    expect(screen.getByRole("button", { name: "What is CWE?" })).toBeVisible();

    expect(screen.getByRole("button", { name: "Rerun audit" })).toBeVisible();
    // A guest run has no owner, so its PDF is authorised by the share token.
    const pdf = screen.getByRole("link", { name: "Download PDF" });
    expect(pdf).toHaveAttribute("href", `/api/runs/${RUN_ID}/report.pdf?token=${SHARE_TOKEN}`);
    expect(pdf).toHaveAttribute("download");
    expect(pdf).not.toHaveAttribute("target");
    await user.click(screen.getByRole("button", { name: "Share" }));
    const shareInput = (await screen.findByLabelText("Share link")) as HTMLInputElement;
    expect(shareInput.value).toContain(`/r/${SHARE_TOKEN}`);
  });

  it("shows the empty-findings state when the audit found nothing", async () => {
    renderReport(
      <ReportView
        report={makeReport({
          run: makeRun({ verdict: "launch", risk_score: 0.0 }),
          findings: [],
          counts: { critical: 0, high: 0, medium: 0, low: 0 },
        })}
      />,
    );
    await waitFor(() => expect(screen.getByText("Launch")).toBeVisible());
    expect(screen.getByText("No problems found")).toBeVisible();
  });

  it("shows the rerun comparison with score change and fixed findings", async () => {
    const user = userEvent.setup();
    renderReport(
      <ReportView
        report={makeReport({
          run: makeRun({
            previous_run_id: PREVIOUS_RUN_ID,
            verdict: "launch",
            risk_score: 1.0,
          }),
          findings: [],
          counts: { critical: 0, high: 0, medium: 0, low: 0 },
          previous_risk_score: 4.3,
          score_change: -3.3,
          resolved_findings: [
            makeFinding({ title: "Database admin key is shipped to the browser" }),
          ],
        })}
      />,
    );

    expect(screen.getByText("Since the last run")).toBeVisible();
    expect(
      screen.getByText("Risk score down 3.3 since the last run (4.3 to 1.0)."),
    ).toBeVisible();
    expect(screen.getByText("Problems fixed").nextElementSibling).toHaveTextContent("1");
    expect(screen.getByRole("heading", { name: "Fixed since the last run" })).toBeVisible();
    expect(screen.getByText("1 problem from the last run no longer shows up.")).toBeVisible();

    // The fixed group starts collapsed.
    expect(
      screen.queryByText("Database admin key is shipped to the browser"),
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show fixed problems" }));
    expect(
      screen.getByText("Database admin key is shipped to the browser"),
    ).toBeVisible();
  });

  it("shows journey steps when the run has them", () => {
    renderReport(
      <ReportView
        report={makeReport({
          journey_steps: [
            { name: "Sign up", status: "passed", screenshot_url: "signup.png", error: null },
          ],
        })}
      />,
    );
    expect(screen.getByText("Journey through the live app")).toBeVisible();
    expect(screen.getByText(/1\. Sign up/)).toBeVisible();
  });

  it("explains the missing journey when the run has none", () => {
    renderReport(<ReportView report={makeReport({ journey_steps: [] })} />);
    expect(screen.getByText("Journey through the live app")).toBeVisible();
    expect(screen.getByText("No screenshots for this audit")).toBeVisible();
  });

  it("hides the PDF link and Share without a share token", () => {
    renderReport(
      <ReportView report={makeReport({ run: makeRun({ share_token: null }) })} />,
    );
    expect(screen.queryByRole("link", { name: "Download PDF" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Share" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Share link")).not.toBeInTheDocument();
  });

  it("is read only when shared: no rerun, a note and a call to action", () => {
    renderReport(<ReportView report={makeReport()} readOnly />);
    expect(screen.getByText("Shared report, read only")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Rerun audit" })).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Add journey login" }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Run your own audit" })).toHaveAttribute(
      "href",
      "/audits/new",
    );
    expect(screen.getByRole("link", { name: "Download PDF" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Share" })).toBeVisible();
  });

  it("gives the owner of a run a PDF link without a token", () => {
    renderReport(
      <ReportView report={makeReport({ run: makeRun({ is_guest: false }) })} />,
    );
    expect(screen.getByRole("link", { name: "Download PDF" })).toHaveAttribute(
      "href",
      `/api/runs/${RUN_ID}/report.pdf`,
    );
  });

  it("uses the shared link's token for the PDF, share link and screenshots", async () => {
    const user = userEvent.setup();
    const urlToken = "token-from-the-url";
    renderReport(
      <ReportView
        readOnly
        shareToken={urlToken}
        report={makeReport({
          // The shared API response never echoes the share token.
          run: makeRun({ share_token: null, is_guest: false }),
          findings: [
            makeFinding({
              evidence: { screenshot_url: `/api/runs/${RUN_ID}/artifacts/home.png` },
            }),
          ],
          journey_steps: [
            {
              name: "Sign up",
              status: "passed",
              screenshot_url: "step-01-signup.png",
              error: null,
            },
          ],
        })}
      />,
    );

    expect(screen.getByRole("link", { name: "Download PDF" })).toHaveAttribute(
      "href",
      `/api/runs/${RUN_ID}/report.pdf?token=${urlToken}`,
    );
    expect(screen.getByAltText("Screenshot of the Sign up step")).toHaveAttribute(
      "src",
      `/api/runs/${RUN_ID}/artifacts/step-01-signup.png?token=${urlToken}`,
    );
    await user.click(screen.getByRole("button", { name: "Show proof" }));
    expect(screen.getByAltText("Screenshot captured during the audit")).toHaveAttribute(
      "src",
      `/api/runs/${RUN_ID}/artifacts/home.png?token=${urlToken}`,
    );
    await user.click(screen.getByRole("button", { name: "Share" }));
    const shareInput = (await screen.findByLabelText("Share link")) as HTMLInputElement;
    expect(shareInput.value).toContain(`/r/${urlToken}`);
  });

  it("keeps the token off the owner's screenshot URLs", () => {
    renderReport(
      <ReportView
        report={makeReport({
          journey_steps: [
            { name: "Sign up", status: "passed", screenshot_url: "signup.png", error: null },
          ],
        })}
      />,
    );
    expect(screen.getByAltText("Screenshot of the Sign up step")).toHaveAttribute(
      "src",
      `/api/runs/${RUN_ID}/artifacts/signup.png`,
    );
  });
});

describe("ReportView coverage", () => {
  function coverageItems() {
    const line = screen.getByRole("list", { name: "What this audit checked" });
    return within(line)
      .getAllByRole("listitem")
      .map((item) => item.textContent);
  }

  it("shows what was checked, from the run's coverage flags", () => {
    renderReport(
      <ReportView
        report={makeReport({
          run: makeRun({ code_checked: true, live_checked: true, journey_ran: true }),
        })}
      />,
    );
    expect(coverageItems()).toEqual([
      "Code checked",
      "Live site checked",
      "Login journey run",
    ]);
    expect(screen.queryByTestId("coverage-banner")).not.toBeInTheDocument();
    expect(screen.queryByTestId("verdict-note")).not.toBeInTheDocument();
    expect(screen.getByText("pocket-notes.example.app")).toBeVisible();
    expect(screen.queryByText("(not checked)")).not.toBeInTheDocument();
  });

  it("warns when the live site was not checked because the domain is not verified", async () => {
    renderReport(
      <ReportView
        report={makeReport({
          run: makeRun({
            live_checked: false,
            journey_ran: false,
            domain_verified: false,
            live_skipped_reason: "domain_not_verified",
            journey_skipped_reason: "domain_not_verified",
          }),
          coverage_notes: [
            "Live site not checked: domain not verified",
            "User journey not run: domain not verified",
          ],
          verdict_reason:
            "Fix first: the live site was not checked (domain not verified), so this report cannot say the deployed app is safe to launch.",
        })}
      />,
    );

    expect(coverageItems()).toEqual([
      "Code checked",
      "Live site not checked",
      "Login journey not run",
    ]);
    const banner = screen.getByRole("region", {
      name: "Live site not checked: domain not verified",
    });
    expect(banner).toHaveTextContent(/The verdict and score cover the code only/);
    expect(banner).toHaveTextContent(/Verify the domain, then rerun/);
    // The banner says it once; the matching server note is not repeated.
    expect(screen.getAllByText("Live site not checked: domain not verified")).toHaveLength(1);
    expect(screen.getByText("User journey not run: domain not verified")).toBeVisible();
    // The live URL is named but marked as not checked.
    expect(screen.getByText("(not checked)")).toBeVisible();
    await waitFor(() =>
      expect(screen.getByTestId("verdict-note")).toHaveTextContent(
        /the live site was not checked \(domain not verified\)/,
      ),
    );
  });

  it("explains failed live checks and leaves the owner's next step off the shared view", () => {
    renderReport(
      <ReportView
        readOnly
        shareToken={SHARE_TOKEN}
        report={makeReport({
          run: makeRun({ live_checked: false, live_skipped_reason: "live_checks_failed" }),
        })}
      />,
    );
    const banner = screen.getByRole("region", {
      name: "Live site not checked: the checks could not finish",
    });
    expect(banner).toHaveTextContent(/could not reach it or finish in time/);
    expect(banner).not.toHaveTextContent(/rerun/i);
  });

  it("says a code-only audit checked the code only, in the banner and under the verdict", () => {
    renderReport(
      <ReportView
        report={makeReport({
          run: makeRun({
            live_url: null,
            live_checked: false,
            live_skipped_reason: "no_live_url",
            journey_skipped_reason: "no_live_url",
          }),
        })}
      />,
    );
    expect(
      screen.getByRole("region", { name: "Live site not checked: no live URL was given" }),
    ).toBeVisible();
    expect(screen.getByText("No live site given")).toBeVisible();
    expect(screen.getByTestId("verdict-note")).toHaveTextContent(
      "Based on the code only. The live site was not checked.",
    );
    expect(screen.queryByText(/The audit checked the live site/)).not.toBeInTheDocument();
  });

  it("notes findings in tests, fixtures or examples that do not count toward the score", () => {
    const { unmount } = renderReport(
      <ReportView report={makeReport({ excluded_from_score: 3 })} />,
    );
    expect(screen.getByTestId("excluded-note")).toHaveTextContent(
      "3 findings in tests, fixtures or examples are shown but do not count toward the score.",
    );
    unmount();

    renderReport(<ReportView report={makeReport({ excluded_from_score: 1 })} />);
    expect(screen.getByTestId("excluded-note")).toHaveTextContent(
      "1 finding in tests, fixtures or examples is shown but does not count toward the score.",
    );
  });

  it("has no excluded note when nothing was left out of the score", () => {
    renderReport(<ReportView report={makeReport({ excluded_from_score: 0 })} />);
    expect(screen.queryByTestId("excluded-note")).not.toBeInTheDocument();
  });

  it("renders the server's coverage notes when the live site was checked", () => {
    renderReport(
      <ReportView
        report={makeReport({
          run: makeRun({ journey_skipped_reason: "no_test_login" }),
          coverage_notes: ["User journey not run: no test login was given"],
        })}
      />,
    );
    expect(
      within(screen.getByRole("list", { name: "Coverage notes" })).getByText(
        "User journey not run: no test login was given",
      ),
    ).toBeVisible();
  });
});

const VERDICT_SENTENCE =
  "There are problems to fix before launch. None of them are emergencies.";
