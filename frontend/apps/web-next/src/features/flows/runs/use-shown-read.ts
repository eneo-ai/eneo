import { skipToken, useQuery, type QueryClient, type UseQueryOptions } from "@tanstack/react-query";
import { useState } from "react";
import { EneoApiError, isFinalError } from "@/lib/api/errors";
import { blockingError, type QueryLike } from "@/components/composites/query-state";
import { runKeys } from "./runs-api";

type RunRead<T> = QueryLike<T> & { failureCount: number };
type RunResourceKey = ReturnType<
  (typeof runKeys)["progress" | "detail" | "steps" | "review" | "reviews"]
>;

// Progress changes the content key, never the right to see that resource.
// Keep only a status, shared by the page and chat for the run's cache lifetime.
function refusalKey([, flowId, , runId, resource]: RunResourceKey) {
  return [...runKeys.run(flowId, runId), "refusal", resource] as const;
}

export function recordRunRefusal(client: QueryClient, key: RunResourceKey, error: EneoApiError) {
  client.setQueryData(refusalKey(key), new EneoApiError("", { status: error.status }));
}

/** Observe a refusal without requesting the resource or reading its contents. */
export function useRunRefusal(key: RunResourceKey) {
  return useQuery<EneoApiError | null>({ queryKey: refusalKey(key), queryFn: skipToken }).data;
}

export function useRunRead<T, K extends RunResourceKey>(
  options: UseQueryOptions<T, Error, T, K>
): RunRead<T> {
  const { queryFn, queryKey } = options;
  const key = refusalKey(queryKey);
  const refused = useRunRefusal(queryKey);
  const read = useQuery({
    ...options,
    queryFn:
      typeof queryFn !== "function"
        ? queryFn
        : async (context) => {
            const { client, signal } = context;
            const prior = client.getQueryData(key);
            try {
              const data = await queryFn(context);
              // A read already in flight at denial cannot restore access.
              if (prior && !signal.aborted && client.getQueryData(key) === prior) {
                client.setQueryData(key, null);
              }
              return data;
            } catch (error) {
              if (!signal.aborted && error instanceof EneoApiError && isFinalError(error)) {
                recordRunRefusal(client, queryKey, error);
              }
              throw error;
            }
          }
  });
  return refused ? { ...read, data: undefined, error: refused, isError: true } : read;
}

/**
 * A read keyed by the run's progress, as the run's page and the chat's run card show it: what it
 * last answered stays while the read of a newer version is pending or has failed
 * (`keepPreviousData` keeps it only while pending), and a failure beside it is a failed refresh
 * (`RefreshError`) until a read answers, its retry included: React Query reports the retry of a
 * read with nothing of its own as pending, without its error, which would take the refresh error,
 * and its button under focus, away.
 */
export function useShownRead<T>(read: RunRead<T>): RunRead<T> {
  // A refusal also withdraws the fallback across a change of progress signature.
  const [last, setLast] = useState(read.data);
  const data = isFinalError(read.error) ? undefined : (read.data ?? last);
  if (data !== last) setLast(data);
  return {
    data,
    isPending: read.isPending,
    isError: read.isError || blockingError(read),
    error: read.error,
    isFetching: read.isFetching,
    fetchStatus: read.fetchStatus,
    errorUpdatedAt: read.errorUpdatedAt,
    dataUpdatedAt: read.dataUpdatedAt,
    failureCount: read.failureCount,
    refetch: read.refetch
  };
}
