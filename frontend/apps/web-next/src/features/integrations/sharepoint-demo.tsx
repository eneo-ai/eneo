import { Button } from "@astryxdesign/core/Button";
import { Selector } from "@astryxdesign/core/Selector";
import { FlaskConical } from "lucide-react";
import { useTranslations } from "use-intl";
import type { Ref } from "react";
import type { Schema } from "@/lib/api/models";

export type ImportScenario = Schema<"SharePointFixtureScenario">;
export const importScenarios = [
  "representative",
  "large_tenant",
  "empty"
] as const satisfies readonly ImportScenario[];
export const setupScenarios = ["fresh", "configured", "connection_error"] as const;
export type SetupScenario = (typeof setupScenarios)[number];

export function SharePointDemoButton({ setup, onClick }: { setup?: boolean; onClick: () => void }) {
  const t = useTranslations();
  return (
    <Button
      label={t(setup ? "sharepoint_setup_fixture_open" : "sharepoint_fixture_open")}
      icon={<FlaskConical aria-hidden />}
      variant="secondary"
      onClick={onClick}
    />
  );
}

export function DemoScenarioPicker<T extends ImportScenario | SetupScenario>({
  value,
  scenarios,
  onChange,
  pickerRef
}: {
  value: T | "invalid";
  scenarios: readonly T[];
  onChange: (value: T) => void;
  pickerRef?: Ref<HTMLDivElement>;
}) {
  const t = useTranslations();
  const labels: Record<ImportScenario | SetupScenario, string> = {
    representative: t("sharepoint_fixture_scenario_representative"),
    large_tenant: t("sharepoint_fixture_scenario_large_tenant"),
    empty: t("sharepoint_fixture_scenario_empty"),
    fresh: t("sharepoint_setup_fixture_scenario_fresh"),
    configured: t("sharepoint_setup_fixture_scenario_configured"),
    connection_error: t("sharepoint_setup_fixture_scenario_connection_error")
  };
  const options = scenarios.map((scenario) => ({
    value: scenario,
    label: labels[scenario]
  }));
  return (
    <div
      ref={pickerRef}
      className="bg-ax-warning-muted rounded-ax-element flex shrink-0 flex-wrap items-center justify-between gap-2 p-3"
    >
      <div className="flex items-start gap-2">
        <FlaskConical aria-hidden className="size-4 shrink-0" />
        <div>
          <p className="text-sm font-semibold">{t("sharepoint_fixture_compact_title")}</p>
          <p className="text-xs">
            {t(
              setupScenarios.some((scenario) => scenario === value)
                ? "sharepoint_demo_local"
                : "sharepoint_fixture_compact_status"
            )}
          </p>
        </div>
      </div>
      <Selector
        label={t("sharepoint_fixture_scenario_label")}
        isLabelHidden
        value={value}
        placeholder={t("sharepoint_fixture_scenario_label")}
        options={options}
        onChange={(v) => {
          const selected = scenarios.find((s) => s === v);
          if (selected) onChange(selected);
        }}
      />
    </div>
  );
}
