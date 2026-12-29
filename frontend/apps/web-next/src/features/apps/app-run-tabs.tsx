import { replaceUrl, useSearchParams } from "@/lib/navigation";
import { useState } from "react";
import { useTranslations } from "use-intl";
import { StatusLabel } from "@/components/composites/status-label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { type App, readAppTab } from "./apps";
import { ResultsTable } from "./results/results-table";
import { RunView } from "./run/run-view";

/**
 * An app's Kör and Resultat tabs, the open one tracked in ?tab=. Shared by the
 * space's app page and the dashboard's; base is the page's own path.
 */
export function AppRunTabs({ app, base }: { app: App; base: string }) {
  const t = useTranslations();
  const searchParams = useSearchParams();
  const tab = readAppTab(searchParams);
  const [recording, setRecording] = useState(false);
  const resultHref = (runId: string) => `${base}/results/${runId}`;

  function selectTab(next: string) {
    const url = new URL(window.location.href);
    url.searchParams.set("tab", next);
    replaceUrl(url);
  }

  return (
    <Tabs value={tab} onValueChange={selectTab}>
      <TabsList>
        <TabsTrigger value="run">
          {t("run")}
          {/* A recording goes on while Resultat is looked at, where only the tab can say so. */}
          {recording && <StatusLabel status="error" label={t("recording_in_progress")} />}
        </TabsTrigger>
        <TabsTrigger value="results">{t("results")}</TabsTrigger>
      </TabsList>
      {/* Kept mounted: a peek at Resultat must not throw away the typed text and delete the uploaded files. */}
      <TabsContent value="run" forceMount className="pt-4 data-[state=inactive]:hidden">
        {/* A form for each app: what is entered for one must not be sent to the next. */}
        <RunView
          key={app.id}
          runActive={tab === "run"}
          app={app}
          resultHref={resultHref}
          onRecordingChange={setRecording}
        />
      </TabsContent>
      <TabsContent value="results" className="pt-4">
        <ResultsTable appId={app.id} resultHref={resultHref} />
      </TabsContent>
    </Tabs>
  );
}
