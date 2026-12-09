// @vitest-environment jsdom
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { bannerOf } from "./banners";
import { renderInApp } from "./render";

it("finds the banner of its alert, with the button that sits beside the alert", () => {
  renderInApp(
    <Banner
      role="alert"
      status="error"
      title="Listan kunde inte hämtas"
      endContent={<Button label="Försök igen" />}
    />
  );
  const alert = screen.getByRole("alert");
  expect(within(alert).queryByRole("button")).toBeNull();

  expect(within(bannerOf(alert)).getByRole("button", { name: "Försök igen" })).toBeTruthy();
});

it("says so when the element is in no banner", () => {
  renderInApp(<Button label="Försök igen" />);
  expect(() => bannerOf(screen.getByRole("button"))).toThrow("not in an Astryx Banner");
});
