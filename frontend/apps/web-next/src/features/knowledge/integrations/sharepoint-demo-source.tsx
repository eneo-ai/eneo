import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { useId, useRef } from "react";
import { useTranslations } from "use-intl";
import { useAppContext } from "@/components/providers/app-context";
import { useSharePointDemoSource } from "@/features/integrations/sharepoint-demo-source";
import { useSectionHeadingLevels } from "@/features/spaces/frame/space-frame";
import { useSpace } from "@/features/spaces/use-space";
import { useFocusRescue } from "@/lib/focus-rescue";
import { SourceStateLabel } from "./source-status";
import { VendorIcon } from "./vendor";

export function SharePointDemoSource() {
  const t = useTranslations();
  const { can } = useAppContext();
  const { routeId } = useSpace();
  const { state, sync, reset } = useSharePointDemoSource();
  const headingId = useId();
  const focusTarget = useRef<HTMLDivElement>(null);
  const rescue = useFocusRescue();
  const announce = useAnnounce();
  const { sub } = useSectionHeadingLevels();
  const admin = can("admin");
  const guidance = {
    "needs-setup": "sharepoint_demo_needs_setup",
    "needs-sync": "sharepoint_demo_needs_sync",
    current: "sharepoint_demo_current"
  } as const;
  const description = admin || state === "current" ? guidance[state] : "sharepoint_demo_ask_admin";

  return (
    <section
      aria-labelledby={headingId}
      className="bg-ax-card border-ax-border rounded-ax-container flex max-w-2xl flex-col gap-4 border p-4 sm:p-6"
    >
      <div className="flex items-start gap-3">
        <VendorIcon type="sharepoint" size={32} />
        <div className="min-w-0">
          <Heading id={headingId} level={sub}>
            {t("sharepoint_demo_source_title")}
          </Heading>
          <p className="text-ax-text-secondary text-sm">{t("sharepoint_demo_local")}</p>
        </div>
      </div>
      <div
        ref={focusTarget}
        tabIndex={-1}
        className="border-ax-border flex flex-col gap-2 border-t pt-4"
      >
        <SourceStateLabel state={state === "current" ? "ok" : "attention"} />
        <p>{t(description)}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        {admin && state === "needs-setup" && (
          <Button
            variant="primary"
            label={t("sharepoint_demo_open_admin")}
            href={`/admin/integrations?sharepoint_fixture=recovery&space=${encodeURIComponent(routeId)}`}
          />
        )}
        {admin && state === "needs-sync" && (
          <Button
            variant="primary"
            label={t("sharepoint_demo_sync")}
            onClick={() => {
              rescue(() => focusTarget.current);
              sync();
              announce(t("sharepoint_demo_current"));
            }}
          />
        )}
        {admin && state !== "needs-setup" && (
          <Button
            label={t("sharepoint_demo_reset")}
            onClick={() => {
              rescue(() => focusTarget.current);
              reset();
              announce(t("sharepoint_demo_needs_setup"));
            }}
          />
        )}
        <Button
          variant="ghost"
          label={t("sharepoint_demo_back")}
          href={`/spaces/${encodeURIComponent(routeId)}/knowledge?tab=integrations`}
        />
      </div>
    </section>
  );
}
