import { describe, expect, it } from "vitest";
import { modelLogoProvider } from "./provider-logo";

describe("modelLogoProvider", () => {
  it("is the maker an administrator has named", () => {
    expect(
      modelLogoProvider({ name: "gemma-3-27b", org: "Google", provider_type: "hosted_vllm" })
    ).toBe("Google");
  });

  it("reads an unnamed maker from the model's name before the host's logo is shown", () => {
    const hosted = (name: string) => modelLogoProvider({ name, provider_type: "openai" });
    // Served through an OpenAI-compatible endpoint, these are not OpenAI's models.
    expect(hosted("gemma-3-27b-it")).toBe("gemini");
    expect(hosted("Meta-Llama-3.3-70B-Instruct")).toBe("meta_llama");
    expect(hosted("claude-sonnet-4")).toBe("anthropic");
    expect(hosted("mistral-large-latest")).toBe("mistral");
    expect(hosted("Qwen3-32B")).toBe("qwen");
    expect(modelLogoProvider({ name: "azure/gpt-4o", provider_type: "azure" })).toBe("openai");
    expect(modelLogoProvider({ name: "o3-mini", provider_type: "azure" })).toBe("openai");
  });

  it("falls back to the provider for a name that says nothing of the maker", () => {
    expect(modelLogoProvider({ name: "kommun-modell-2", provider_type: "hosted_vllm" })).toBe(
      "hosted_vllm"
    );
    // "o" followed by a digit inside another word is not an OpenAI model.
    expect(modelLogoProvider({ name: "solo2-chat", provider_type: "hosted_vllm" })).toBe(
      "hosted_vllm"
    );
    expect(modelLogoProvider({ name: "x", org: "  ", provider_type: "azure" })).toBe("azure");
    expect(modelLogoProvider(undefined)).toBeUndefined();
  });
});
