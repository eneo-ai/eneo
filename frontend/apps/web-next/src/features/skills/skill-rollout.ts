import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import type { Schema } from "@/lib/api/models";

type Adoption = Schema<"SkillAdoptionProjectionPagePublic">;
export type RolloutScope = { assistants: boolean; apps: boolean; personalChat: boolean };
export type RolloutReason =
  Schema<"AssistantPinAdvanceIncompatibleReason"> | Schema<"AppPinAdvanceIncompatibleReason">;
type PhaseStatus = "pending" | "running" | "completed" | "stopped" | "failed";
export type RolloutPhase = {
  status: PhaseStatus;
  cursor: string | null;
  updated: number;
  total: number;
  concurrent: number;
  incompatible: number;
  reasons: Partial<Record<RolloutReason, number>>;
  error: unknown;
};
export type RolloutProgress = {
  revisionId: string;
  status: "running" | "completed" | "stopped" | "failed";
  /** When it stopped running, whatever the outcome. Counts read before that are out of date. */
  endedAt: number | null;
  stage: "assistants" | "apps" | "done";
  assistants: RolloutPhase | null;
  apps: RolloutPhase | null;
  reviewedPersonalChatPin: string | null;
  personalChatError: unknown;
  personalChat: "pending" | "advanced" | "changed" | "failed" | "not_applicable";
  stopRequested: boolean;
};

/** Only bindings on other versions are candidates for the selected publication. */
export function bindingsToAdvance(summary: NonNullable<Adoption["summary"]>, revisionId: string) {
  const current = summary.revision_counts.find((row) => row.revision_id === revisionId);
  return {
    assistants: summary.assistant_count - (current?.assistant_count ?? 0),
    apps: summary.app_count - (current?.app_count ?? 0),
    personalChat: Boolean(summary.personal_chat && summary.personal_chat.revision_id !== revisionId)
  };
}

export function initialRollout(
  scope: RolloutScope,
  adoption: Adoption | null,
  revisionId: string,
  previous?: RolloutProgress | null
): RolloutProgress {
  if (previous && previous.revisionId !== revisionId) {
    throw new Error("Cannot resume a Skill binding update for a different revision.");
  }
  const pinned = adoption?.summary?.personal_chat?.revision_id ?? null;
  const reviewedPersonalChatPin = previous ? previous.reviewedPersonalChatPin : pinned;
  function personalChatStatus(): RolloutProgress["personalChat"] {
    if (!scope.personalChat) return "not_applicable";
    if (previous?.personalChat === "advanced") return "advanced";
    if (previous?.personalChat === "changed")
      return adoption?.summary && (!pinned || pinned === revisionId) ? "not_applicable" : "changed";
    if (!adoption?.summary) return reviewedPersonalChatPin ? "pending" : "failed";
    if (!pinned || pinned === revisionId) return "not_applicable";
    return pinned === reviewedPersonalChatPin ? "pending" : "changed";
  }
  const personalChat = personalChatStatus();
  if (previous)
    return {
      ...previous,
      status: "running",
      endedAt: null,
      stopRequested: false,
      personalChat,
      personalChatError: personalChat === "failed" ? previous.personalChatError : null
    };
  const targets = adoption?.summary && bindingsToAdvance(adoption.summary, revisionId);
  const phase = (total: number): RolloutPhase => ({
    status: "pending",
    cursor: null,
    updated: 0,
    concurrent: 0,
    incompatible: 0,
    reasons: {},
    error: null,
    total
  });
  return {
    revisionId,
    status: "running",
    endedAt: null,
    stage: scope.assistants ? "assistants" : scope.apps ? "apps" : "done",
    assistants: scope.assistants ? phase(targets?.assistants ?? 0) : null,
    apps: scope.apps ? phase(targets?.apps ?? 0) : null,
    stopRequested: false,
    reviewedPersonalChatPin,
    personalChatError: null,
    personalChat
  };
}

/** Counts describe one committed page. Keep its next cursor and completed phases for explicit resume. */
export async function advancePublishedBindings({
  skillId,
  revisionId,
  adoption,
  scope,
  stopped,
  onProgress,
  resume
}: {
  skillId: string;
  revisionId: string;
  adoption: Adoption | null;
  scope: RolloutScope;
  stopped: () => boolean;
  onProgress: (update: Partial<RolloutProgress>) => void;
  resume?: RolloutProgress | null;
}): Promise<"completed" | "stopped" | "failed"> {
  const state = initialRollout(scope, adoption, revisionId, resume);
  const path = { skill_id: skillId };
  const personalChat =
    state.personalChat === "pending" && state.reviewedPersonalChatPin
      ? unwrap(
          browserApi.POST("/api/v1/skills/organization/{skill_id}/personal-chat/advance/", {
            params: { path },
            body: {
              expected_pinned_revision_id: state.reviewedPersonalChatPin,
              expected_published_revision_id: revisionId
            }
          })
        ).then(
          () => {
            onProgress({ personalChat: "advanced" });
            return "advanced" as const;
          },
          (cause) => {
            onProgress({ personalChat: "failed", personalChatError: cause });
            return "failed" as const;
          }
        )
      : Promise.resolve(state.personalChat);
  let outcome: "completed" | "stopped" | "failed" = "completed";
  for (const kind of ["assistants", "apps"] as const) {
    let phase = state[kind];
    if (!phase || phase.status === "completed") continue;
    const report = (next: RolloutPhase) => {
      phase = next;
      state[kind] = next;
      onProgress(
        kind === "assistants" ? { stage: kind, assistants: next } : { stage: kind, apps: next }
      );
    };
    try {
      do {
        if (stopped()) {
          report({ ...phase, status: "stopped" });
          outcome = "stopped";
          break;
        }
        report({ ...phase, status: "running", error: null });
        const body = { expected_published_revision_id: revisionId, cursor: phase.cursor };
        const chunk =
          kind === "assistants"
            ? await unwrap(
                browserApi.POST("/api/v1/skills/organization/{skill_id}/assistants/advance/", {
                  params: { path },
                  body
                })
              )
            : await unwrap(
                browserApi.POST("/api/v1/skills/organization/{skill_id}/apps/advance/", {
                  params: { path },
                  body
                })
              );
        const reasons = { ...phase.reasons };
        for (const item of chunk.outcomes) {
          if (item.outcome === "incompatible" && item.reason)
            reasons[item.reason] = (reasons[item.reason] ?? 0) + 1;
        }
        const updated = phase.updated + chunk.counts.advanced;
        const concurrent = phase.concurrent + chunk.counts.concurrent_change;
        const incompatible = phase.incompatible + chunk.counts.incompatible;
        report({
          ...phase,
          reasons,
          updated,
          concurrent,
          incompatible,
          total: Math.max(phase.total, updated + concurrent + incompatible),
          cursor: chunk.next_cursor ?? null,
          status: chunk.next_cursor ? "running" : "completed"
        });
      } while (phase.cursor);
    } catch (error) {
      report({ ...phase, status: "failed", error });
      outcome = "failed";
    }
    if (outcome !== "completed") break;
  }
  if ((await personalChat) === "failed" && outcome === "completed") outcome = "failed";
  onProgress({ status: outcome, stage: "done", endedAt: Date.now() });
  return outcome;
}
