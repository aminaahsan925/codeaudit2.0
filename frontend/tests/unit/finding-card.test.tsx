import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { FindingCard, findingLocation } from "@/components/finding-card";

import { makeFinding, RUN_ID, SHARE_TOKEN } from "./fixtures";

describe("findingLocation", () => {
  it("formats file and line", () => {
    expect(findingLocation(makeFinding())).toBe("src/lib/db.ts:4");
  });

  it("formats a line range", () => {
    expect(findingLocation(makeFinding({ start_line: 4, end_line: 6 }))).toBe(
      "src/lib/db.ts:4-6",
    );
  });

  it("returns null without a file", () => {
    expect(
      findingLocation(makeFinding({ file: null, start_line: null, end_line: null })),
    ).toBeNull();
  });
});

describe("FindingCard", () => {
  it("shows severity, title and location collapsed", () => {
    render(<FindingCard finding={makeFinding()} index={1} runId={RUN_ID} />);
    expect(screen.getByText("Critical")).toBeVisible();
    expect(
      screen.getByText("Database admin key is shipped to the browser"),
    ).toBeVisible();
    expect(screen.getByText("src/lib/db.ts:4")).toBeVisible();
    expect(screen.getByRole("button", { name: "Show proof" })).toBeVisible();
    expect(screen.queryByText("Code")).not.toBeInTheDocument();
  });

  it("leads with the plain-English risk, then the technical name and CWE", () => {
    render(<FindingCard finding={makeFinding()} index={1} runId={RUN_ID} />);
    expect(
      screen.getByRole("heading", {
        level: 3,
        name: "A secret value is written into your code",
      }),
    ).toBeVisible();
    expect(screen.getByText("Exposed secret, CWE-798")).toBeVisible();
    expect(screen.getByText("Built-in check")).toBeVisible();
    expect(screen.getByRole("button", { name: "What is Critical severity?" })).toBeVisible();
    expect(screen.getByRole("button", { name: "What is CWE?" })).toBeVisible();
  });

  it("expands to show snippet, trace, evidence, AI verdict and fix guidance", async () => {
    const user = userEvent.setup();
    render(
      <FindingCard
        finding={makeFinding({
          trace: [
            {
              file: "src/routes/notes.ts",
              line: 12,
              snippet: "const id = req.params.id;",
              label: "User input enters here",
            },
            {
              file: "src/db/notes.ts",
              line: 8,
              snippet: "db.query(`SELECT * FROM notes WHERE id = ${id}`)",
              label: "Input reaches the query",
            },
          ],
          evidence: {
            http: {
              method: "GET",
              url: "https://app.example.com/api/notes/1042",
              status: 200,
              request_headers: { cookie: "session=abc" },
              response_headers: { "content-type": "application/json" },
              body_excerpt: '{"note": "someone else\'s"}',
            },
          },
          ai_verdict: {
            verdict: "confirmed",
            reason: "The query builds SQL from the id parameter.",
            quoted_code: "db.query(`SELECT * FROM notes WHERE id = ${id}`)",
          },
        })}
        index={2}
        runId={RUN_ID}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Show proof" }));

    // Evidence opens first: the code and the live request.
    expect(screen.getByRole("tab", { name: "Evidence" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("Code")).toBeVisible();
    expect(screen.getByText(/const adminKey/)).toBeVisible();
    expect(screen.getByText("Live request")).toBeVisible();
    expect(screen.getByText(/\/api\/notes\/1042/)).toBeVisible();

    await user.click(screen.getByRole("tab", { name: "Trace" }));
    expect(screen.getByText("Data flow")).toBeVisible();
    expect(screen.getByText("User input enters here")).toBeVisible();

    await user.click(screen.getByRole("tab", { name: "Review note" }));
    expect(screen.getByText("Review: Confirmed")).toBeVisible();
    expect(screen.getByText("The query builds SQL from the id parameter.")).toBeVisible();

    await user.click(screen.getByRole("tab", { name: "How to fix" }));
    expect(screen.getByRole("tab", { name: "How to fix" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("heading", { name: "Why it matters" })).toBeVisible();
  });

  it("numbers the code lines and flags the finding's line", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <FindingCard
        finding={makeFinding({
          snippet: 'import db from "./db";\nconst adminKey = "sk_live_****";',
          start_line: 3,
          end_line: 4,
        })}
        index={1}
        runId={RUN_ID}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Show proof" }));
    const flagged = container.querySelectorAll("[data-flagged]");
    expect(flagged).toHaveLength(2);
    expect(flagged[1]).toHaveTextContent(/^4const adminKey/);
    expect(screen.getAllByText("(flagged line)", { exact: false })).toHaveLength(2);
  });

  it("only offers tabs that have content", async () => {
    const user = userEvent.setup();
    render(
      <FindingCard
        finding={makeFinding({ trace: [], ai_verdict: null, fix_guidance: null })}
        index={1}
        runId={RUN_ID}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Show proof" }));
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["Evidence"]);
  });

  it("renders package evidence and secret previews", async () => {
    const user = userEvent.setup();
    render(
      <FindingCard
        finding={makeFinding({
          evidence: {
            package: { name: "lodash", version: "4.17.20", advisory: "GHSA-123" },
            secret_preview: "sk_live_••••",
          },
        })}
        index={1}
        runId={RUN_ID}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Show proof" }));
    expect(screen.getByText("Package")).toBeVisible();
    expect(screen.getByText(/lodash 4.17.20/)).toBeVisible();
    expect(screen.getByText("GHSA-123", { exact: false })).toBeVisible();
    expect(screen.getByText("Secret preview")).toBeVisible();
    expect(screen.getByText("sk_live_••••")).toBeVisible();
  });

  it("renders a screenshot from evidence when present", async () => {
    const user = userEvent.setup();
    render(
      <FindingCard
        finding={makeFinding({
          evidence: { screenshot_url: `/api/runs/${RUN_ID}/artifacts/checkout.png` },
        })}
        index={1}
        runId={RUN_ID}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Show proof" }));
    const img = screen.getByAltText("Screenshot captured during the audit");
    expect(img).toHaveAttribute("src", `/api/runs/${RUN_ID}/artifacts/checkout.png`);
  });

  it("adds the share token to the screenshot URL on the shared view", async () => {
    const user = userEvent.setup();
    render(
      <FindingCard
        finding={makeFinding({
          evidence: { screenshot_url: `/api/runs/${RUN_ID}/artifacts/checkout.png` },
        })}
        index={1}
        runId={RUN_ID}
        artifactToken={SHARE_TOKEN}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Show proof" }));
    expect(screen.getByAltText("Screenshot captured during the audit")).toHaveAttribute(
      "src",
      `/api/runs/${RUN_ID}/artifacts/checkout.png?token=${SHARE_TOKEN}`,
    );
  });

  it("shows a placeholder instead of a broken image when the screenshot is gone", async () => {
    const user = userEvent.setup();
    render(
      <FindingCard
        finding={makeFinding({
          evidence: { screenshot_url: `/api/runs/${RUN_ID}/artifacts/checkout.png` },
        })}
        index={1}
        runId={RUN_ID}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Show proof" }));
    fireEvent.error(screen.getByAltText("Screenshot captured during the audit"));
    expect(
      screen.queryByAltText("Screenshot captured during the audit"),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("img", { name: "This screenshot is no longer available." }),
    ).toBeVisible();
  });

  it("switches proof tabs on the first click and shows only the chosen panel", async () => {
    const user = userEvent.setup();
    render(
      <FindingCard
        finding={makeFinding({
          trace: [
            {
              file: "src/routes/notes.ts",
              line: 12,
              snippet: "const id = req.params.id;",
              label: "User input enters here",
            },
          ],
          ai_verdict: {
            verdict: "needs_review",
            reason: "Check where the key is used.",
            quoted_code: "",
          },
        })}
        index={1}
        runId={RUN_ID}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Show proof" }));
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
      "Evidence",
      "Trace",
      "How to fix",
      "Review note",
    ]);

    const steps = [
      ["Review note", "Check where the key is used."],
      ["Trace", "User input enters here"],
      ["How to fix", "Why it matters"],
      ["Evidence", "const adminKey"],
    ] as const;
    for (const [name, text] of steps) {
      await user.click(screen.getByRole("tab", { name }));
      const selected = screen.getAllByRole("tab", { selected: true });
      expect(selected.map((tab) => tab.textContent)).toEqual([name]);
      // One panel at a time, labelled by the chosen tab, with its content.
      const panels = screen.getAllByRole("tabpanel");
      expect(panels).toHaveLength(1);
      expect(panels[0]).toHaveAccessibleName(name);
      expect(panels[0]).toHaveTextContent(text);
    }
  });

  it("moves between proof tabs with the arrow keys", async () => {
    const user = userEvent.setup();
    render(
      <FindingCard
        finding={makeFinding({
          ai_verdict: { verdict: "confirmed", reason: "Real key.", quoted_code: "" },
        })}
        index={1}
        runId={RUN_ID}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Show proof" }));
    const evidence = screen.getByRole("tab", { name: "Evidence" });
    expect(evidence).toHaveAttribute("tabindex", "0");
    expect(screen.getByRole("tab", { name: "How to fix" })).toHaveAttribute("tabindex", "-1");

    evidence.focus();
    await user.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "How to fix" })).toHaveFocus();
    expect(screen.getByRole("tab", { name: "How to fix" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await user.keyboard("{End}");
    expect(screen.getByRole("tab", { name: "Review note" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByText("Real key.")).toBeVisible();
    await user.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "Evidence" })).toHaveFocus();
  });

  it("hides the proof again on a second click", async () => {
    const user = userEvent.setup();
    render(<FindingCard finding={makeFinding()} index={1} runId={RUN_ID} />);
    await user.click(screen.getByRole("button", { name: "Show proof" }));
    expect(screen.getByText("Code")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Hide proof" }));
    expect(screen.queryByText("Code")).not.toBeInTheDocument();
  });
});
