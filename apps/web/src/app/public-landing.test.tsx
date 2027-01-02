import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import Home from "@/app/page";

describe("public landing page", () => {
  it("remains available without staff authentication", () => {
    render(<Home />);
    expect(
      screen.getByRole("heading", {
        name: "Make room for a little maths magic.",
      }),
    ).toBeTruthy();
    expect(screen.getByText("Example daily challenge")).toBeTruthy();
  });
});
