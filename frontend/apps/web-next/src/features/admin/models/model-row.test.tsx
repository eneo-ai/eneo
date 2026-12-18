// @vitest-environment jsdom
import { fireEvent, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import type { AdminModel } from "./models";
import { ModelRow } from "./model-row";

const api = vi.hoisted(() => ({ POST: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));

it("locks a historical migrated model even when rendered directly", () => {
  const model = {
    id: "old",
    name: "gpt-4o",
    nickname: "Old model",
    is_org_enabled: false,
    is_locked: false,
    migrated_to_model_id: "replacement"
  } as AdminModel;
  renderInApp(
    <ModelRow
      model={model}
      kind="completion"
      layout="list"
      classifications={[]}
      securityEnabled={false}
      onAction={vi.fn()}
    />
  );
  const toggle = screen.getByRole("switch", { name: "Aktivera Old model" });
  expect(toggle.getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(toggle);
  expect(api.POST).not.toHaveBeenCalled();
});

it.each(["transcription", "completion"] as const)(
  "gives a remedy for a blocked region on a saved %s model",
  async (kind) => {
    const model = {
      id: "bedrock",
      name: "ap-southeast-99/example",
      nickname: "Saved model",
      provider_type: "bedrock",
      is_org_enabled: true,
      is_deprecated: false,
      route_issue: "unsupported_bedrock_region"
    } satisfies AdminModel;
    const { container } = renderInApp(
      <ul>
        <ModelRow
          model={model}
          kind={kind}
          layout="list"
          classifications={[]}
          securityEnabled={false}
          onAction={vi.fn()}
        />
      </ul>
    );
    expect(screen.getByText("Bedrock-regionen stöds inte")).toBeTruthy();
    expect(
      screen.getByText(
        kind === "completion"
          ? /Kontrollera regionen i modell-id/
          : /Lägg till en ersättningsmodell/
      )
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "Saved model" })).toBeTruthy();
    await expectNoAxeViolations(container);
  }
);
