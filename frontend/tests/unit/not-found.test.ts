import { describe, expect, it } from "vitest";

import { metadata } from "@/app/not-found";

describe("not-found page", () => {
  it("titles the page so the root template reads 'Page not found | LaunchAudit'", () => {
    expect(metadata.title).toBe("Page not found");
  });
});
