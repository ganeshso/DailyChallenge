import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import {
  EmptyState,
  ErrorState,
  LoadingIndicator,
} from "@/components/ui/async-state";

describe("shared asynchronous states", () => {
  it("announces loading politely", () => {
    render(<LoadingIndicator label="Loading group list" />);
    expect(screen.getByRole("status").getAttribute("aria-busy")).toBe("true");
  });

  it("renders a safe error with an optional retry action", () => {
    render(
      <ErrorState
        message="Please try again later."
        onRetry={() => undefined}
        title="Unable to load"
      />,
    );
    expect(screen.getByRole("alert")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });

  it("renders an accessible empty state", () => {
    render(
      <EmptyState message="There are no items yet." title="Nothing here yet" />,
    );
    expect(screen.getByRole("status").textContent).toContain(
      "There are no items yet.",
    );
  });
});
