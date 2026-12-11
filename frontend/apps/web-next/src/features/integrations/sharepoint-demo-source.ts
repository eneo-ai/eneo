import { skipToken, useQuery, useQueryClient } from "@tanstack/react-query";
import { useAppContext } from "@/components/providers/app-context";

type DemoState = "needs-setup" | "needs-sync" | "current";

export function demoSourceHref(space: string | null) {
  const routeId = space && /^[a-zA-Z0-9_-]+$/.test(space) ? space : "personal";
  return `/spaces/${routeId}/knowledge?sharepoint_fixture=recovery`;
}

/** One practice source per signed-in account and tab. Only its lifecycle is persisted. */
export function useSharePointDemoSource() {
  const { tenant, user } = useAppContext();
  const client = useQueryClient();
  const key = ["sharepoint-recovery-demo", tenant.id, user.id];
  const storageKey = JSON.stringify(key);
  const { data: state = "needs-setup" } = useQuery<DemoState>({
    queryKey: key,
    queryFn: skipToken,
    initialData: (): DemoState => {
      try {
        const saved = sessionStorage.getItem(storageKey);
        if (saved === "needs-sync" || saved === "current") return saved;
      } catch {
        // Storage can be disabled. Navigation still shares the in-memory state.
      }
      return "needs-setup";
    },
    gcTime: Infinity
  });

  function change(next: DemoState) {
    client.setQueryData(key, next);
    try {
      sessionStorage.setItem(storageKey, next);
    } catch {
      // The in-memory update is enough for this visit.
    }
  }

  return {
    state,
    connect: () => {
      if (state === "needs-setup") change("needs-sync");
    },
    sync: () => {
      if (state === "needs-sync") change("current");
    },
    reset: () => change("needs-setup")
  };
}
