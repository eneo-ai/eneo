import type { TranscriptionModel } from "@eneo/eneo-js";
import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { m } from "$lib/paraglide/messages";
import ModelNameCell from "./ModelNameCell.svelte";
import "../../../../app.css";

it("marks saved models with an unsupported route without treating them as deprecated", async () => {
  const model: TranscriptionModel = {
    id: "saved",
    name: "ap-southeast-99/example",
    nickname: "Saved model",
    provider_type: "bedrock",
    is_org_enabled: true,
    is_deprecated: false,
    route_issue: "unsupported_bedrock_region"
  };
  render(ModelNameCell, { model, type: "transcriptionModel" });
  await expect.element(page.getByText(m.model_region_unsupported())).toBeVisible();
  await expect.element(page.getByText(m.model_region_replace())).toBeVisible();
  await expect.element(page.getByText(m.model_label_deprecated())).not.toBeInTheDocument();
});
