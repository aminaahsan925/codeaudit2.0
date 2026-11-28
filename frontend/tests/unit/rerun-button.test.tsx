import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { RerunButton } from "@/components/rerun-button";

import { makeRun, RUN_ID } from "./fixtures";
import { renderWithQueryClient } from "./test-utils";

const NEW_RUN_ID = "99999999-9999-4999-8999-999999999999";
const push = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
}));

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function stubFetch(impl: (req: Request) => Promise<Response>) {
  const fn = vi.fn(impl);
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => {
  vi.unstubAllGlobals();
  push.mockClear();
  window.localStorage.clear();
});

describe("RerunButton", () => {
  it("reruns without a body and opens the new run", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch(async () =>
      json(makeRun({ id: NEW_RUN_ID, status: "queued" }), 201),
    );
    renderWithQueryClient(<RerunButton runId={RUN_ID} hasJourney={false} />);

    await user.click(screen.getByRole("button", { name: "Rerun audit" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith(`/audits/${NEW_RUN_ID}`));
    const req = fetchMock.mock.calls[0]![0];
    expect(new URL(req.url).pathname).toBe(`/api/runs/${RUN_ID}/rerun`);
    expect(req.method).toBe("POST");
    expect(await req.text()).toBe("");
  });

  it("offers only the journey login, with no domain token field", async () => {
    const user = userEvent.setup();
    renderWithQueryClient(<RerunButton runId={RUN_ID} hasJourney />);

    await user.click(screen.getByRole("button", { name: "Add journey login" }));

    expect(screen.getByLabelText("Journey test email")).toBeVisible();
    expect(screen.getByLabelText("Journey test password")).toBeVisible();
    expect(screen.queryByLabelText(/token/i)).not.toBeInTheDocument();
    expect(screen.getByText(/verification file is still in place/)).toBeVisible();
  });

  it("sends only the journey login in the rerun body", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch(async () =>
      json(makeRun({ id: NEW_RUN_ID, status: "queued" }), 201),
    );
    renderWithQueryClient(<RerunButton runId={RUN_ID} hasJourney />);

    await user.click(screen.getByRole("button", { name: "Add journey login" }));
    await user.type(screen.getByLabelText("Journey test email"), " tester@example.com ");
    await user.type(screen.getByLabelText("Journey test password"), "hunter2");
    await user.click(screen.getByRole("button", { name: "Rerun audit" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith(`/audits/${NEW_RUN_ID}`));
    expect(await fetchMock.mock.calls[0]![0].json()).toEqual({
      journey_email: "tester@example.com",
      journey_password: "hunter2",
    });
  });

  it("asks for both journey fields before rerunning", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch(async () => json(makeRun(), 201));
    renderWithQueryClient(<RerunButton runId={RUN_ID} hasJourney />);

    await user.click(screen.getByRole("button", { name: "Add journey login" }));
    await user.type(screen.getByLabelText("Journey test email"), "tester@example.com");
    await user.click(screen.getByRole("button", { name: "Rerun audit" }));

    expect(
      screen.getByText("Provide both a journey email and password, or neither."),
    ).toBeVisible();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("shows the API error when the rerun cannot start", async () => {
    const user = userEvent.setup();
    stubFetch(async () =>
      json({ error: { code: "forbidden", message: "This run belongs to someone else." } }, 403),
    );
    renderWithQueryClient(<RerunButton runId={RUN_ID} hasJourney={false} />);

    await user.click(screen.getByRole("button", { name: "Rerun audit" }));

    expect(
      await screen.findByText("The rerun could not start: This run belongs to someone else."),
    ).toBeVisible();
    expect(push).not.toHaveBeenCalled();
  });
});
