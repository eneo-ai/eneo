// @vitest-environment jsdom
import { useQuery } from "@tanstack/react-query";
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { QueryStateBoundary } from "@/components/composites/query-state";
import { renderInApp } from "@/test/render";
import { PublicPage } from "./public-page";

afterEach(cleanup);

it("takes the keyboard's place when what was tried again has come", async () => {
  let read = () => Promise.reject<string>(new Error("away"));
  function Options() {
    const options = useQuery({ queryKey: ["options"], queryFn: () => read() });
    return <QueryStateBoundary query={options}>{(text) => <p>{text}</p>}</QueryStateBoundary>;
  }
  renderInApp(
    <PublicPage title="Logga in" accessibilityStatementUrl={null}>
      <Options />
    </PublicPage>
  );
  const retry = await screen.findByRole("button", { name: /^Försök igen/ });
  read = () => Promise.resolve("Inloggning med SSO");
  retry.focus();
  fireEvent.click(retry);
  expect(await screen.findByText("Inloggning med SSO")).toBeTruthy();
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("main")));
});
