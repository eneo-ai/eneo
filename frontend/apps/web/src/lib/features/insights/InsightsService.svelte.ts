/*
    Copyright (c) 2024 Sundsvalls Kommun
*/

import { browser } from "$app/environment";
import { PAGINATION } from "$lib/core/constants";
import { createClassContext } from "$lib/core/helpers/createClassContext";
import { getEneo } from "$lib/core/Eneo";
import { periodQuery, type Period } from "$lib/core/helpers/period";
import { untrack } from "svelte";
import { SvelteSet } from "svelte/reactivity";
import type { ChatPartner, Conversation, ConversationSparse, Eneo } from "@eneo/eneo-js";
import { ChosenPeriod } from "./ChosenPeriod.svelte";
import { PeriodFigures } from "./PeriodFigures.svelte";

type InsightStatistics = Awaited<ReturnType<Eneo["analytics"]["insights"]["statistics"]>>;

class InsightsService {
  #eneo: Eneo;
  /** The period for all insight requests */
  chosen = new ChosenPeriod(() => {
    this.#clearConversations();
    // To be asked again, about the dates that are chosen now.
    this.draft ||= this.question;
    this.#clearAnalysis();
  });
  /** Last chat partner */
  #chatPartner: ChatPartner = $state()!;
  /** Some basic statistics */
  statistics: PeriodFigures<InsightStatistics, Period & ChatPartner>;
  // Conversation handling
  conversationFilter = $state("");
  /** There is an answer for the period. Without one the list says nothing about it. */
  conversationsLoaded = $state(false);
  /** The latest request for conversations failed. Stays while they are loaded again. */
  conversationsFailed = $state(false);
  /** What is on its way to the list: a new one, or its next page. An earlier request, whose
   * answer is left out, does not count. */
  conversationsLoading = $state<"list" | "more" | null>(null);
  #nextCursor = $state<string | undefined>(undefined);
  /** Conversations to explore */
  conversations: ConversationSparse[] = $state([]);
  totalConversationCount = $state(0);
  hasMoreConversations = $derived(Boolean(this.#nextCursor));
  /** Currently previewed conversation */
  previewedConversation = $state<Conversation | null>(null);
  /** The one that was chosen last is on its way. */
  previewLoading = $state(false);
  previewLoadError = $state<string | null>(null);
  // Handling to ask some stuff
  /** The question that is being written. */
  draft = $state("");
  /** A question about the chat partner is being answered. */
  asking = $state(false);
  /** The one that was asked last. */
  question = $state("");
  answer = $state("");
  analysisJobId = $state<string | null>(null);
  analysisJobStatus = $state<"queued" | "processing" | "completed" | "failed" | null>(null);
  analysisJobError = $state<string | null>(null);

  #previewRequestId = 0;
  #analysisPollRequestId = 0;
  #conversationsRequestId = 0;
  #lastConversationsKey: string | null = null;

  constructor(eneo = getEneo(), chatPartner: () => ChatPartner) {
    this.#eneo = eneo;

    this.statistics = new PeriodFigures(
      () => {
        const partner = chatPartner();
        return partner && { ...this.chosen.value, type: partner.type, id: partner.id };
      },
      ({ start, end, ...chatPartner }) =>
        this.#eneo.analytics.insights.statistics({ chatPartner, ...periodQuery({ start, end }) })
    );

    $effect(() => {
      const currentPartner = chatPartner();
      if (!currentPartner) {
        return;
      }
      const hasPartnerChanged =
        !this.#chatPartner ||
        this.#chatPartner.id !== currentPartner.id ||
        this.#chatPartner.type !== currentPartner.type;

      this.#chatPartner = currentPartner;

      if (!hasPartnerChanged) {
        return;
      }

      this.conversationFilter = "";
      this.#clearAnalysis();
      this.#clearConversations();
    });

    $effect(() => {
      if (!this.chosen.value || !this.#chatPartner?.id) {
        return;
      }
      // It reads and sets state of its own. When a failure set that, the effect ran again, and
      // asked again, for as long as the server refused.
      untrack(() => void this.#updateConversations());
    });
  }

  /** Those that were loaded are for another period or chat partner. */
  #clearConversations() {
    this.#conversationsRequestId += 1;
    this.#lastConversationsKey = null;
    this.#nextCursor = undefined;
    this.conversations = [];
    this.totalConversationCount = 0;
    this.conversationsLoaded = false;
    this.conversationsFailed = false;
    this.conversationsLoading = null;
    this.#clearPreview();
  }

  /** The conversation that was opened from the list, also one that is on its way. */
  #clearPreview() {
    this.#previewRequestId += 1;
    this.previewedConversation = null;
    this.previewLoading = false;
    this.previewLoadError = null;
  }

  /** The question that was asked, and its answer, also one that is on its way. */
  #clearAnalysis() {
    this.#analysisPollRequestId += 1;
    this.asking = false;
    this.question = "";
    this.answer = "";
    this.analysisJobId = null;
    this.analysisJobStatus = null;
    this.analysisJobError = null;
  }

  async #updateConversations(append = false) {
    // Should only run during effect by default, but let's prevent this being called on the server.
    if (!browser || !this.#chatPartner) return;

    const { startDate, endDate } = periodQuery(this.chosen.value);
    const conversationsKey = [
      this.#chatPartner.type,
      this.#chatPartner.id,
      startDate,
      endDate,
      this.conversationFilter.trim()
    ].join("|");

    if (
      !append &&
      this.conversationsLoaded &&
      this.#lastConversationsKey === conversationsKey &&
      !this.conversationsFailed
    ) {
      return;
    }

    if (!append) {
      this.#lastConversationsKey = conversationsKey;
    }

    const requestId = ++this.#conversationsRequestId;
    this.conversationsLoading = append ? "more" : "list";

    try {
      const conversations = await this.#eneo.analytics.insights.conversations.list({
        chatPartner: this.#chatPartner,
        startDate,
        endDate,
        nextCursor: append ? this.#nextCursor : undefined,
        limit: PAGINATION.PAGE_SIZE,
        nameFilter: this.conversationFilter || undefined
      });

      if (requestId !== this.#conversationsRequestId) {
        return;
      }

      if (append) {
        const seen = new SvelteSet(this.conversations.map((conversation) => conversation.id));
        const merged = [...this.conversations];
        for (const conversation of conversations.items) {
          if (!seen.has(conversation.id)) {
            merged.push(conversation);
            seen.add(conversation.id);
          }
        }
        this.conversations = merged;
      } else {
        this.conversations = conversations.items;
      }

      this.#nextCursor = conversations.next_cursor ?? undefined;
      this.totalConversationCount = conversations.total_count;
      this.conversationsLoaded = true;
      this.conversationsFailed = false;
    } catch (error) {
      if (requestId !== this.#conversationsRequestId) {
        return;
      }
      if (!append) {
        this.#clearConversations();
      }
      this.conversationsFailed = true;
    }
    this.conversationsLoading = null;
  }

  async loadMoreConversations() {
    if (this.hasMoreConversations) await this.#updateConversations(true);
  }

  /** Asks again for what could not be loaded: the next page, or the list from its start. */
  retryConversations() {
    return this.#updateConversations(this.hasMoreConversations);
  }

  async searchConversations(nameFilter: string) {
    const normalized = nameFilter.trim();
    if (normalized === this.conversationFilter.trim()) {
      return;
    }
    this.conversationFilter = normalized;
    this.#nextCursor = undefined;
    this.conversationsFailed = false;
    this.#clearPreview();
    await this.#updateConversations();
  }

  async loadConversationPreview(conversation: { id: string }) {
    this.previewLoadError = null;
    this.previewLoading = true;
    const requestId = ++this.#previewRequestId;
    const isCurrent = () => requestId === this.#previewRequestId;
    try {
      const loaded = await this.#eneo.analytics.insights.conversations.get(conversation);
      if (isCurrent()) this.previewedConversation = loaded;
    } catch {
      if (isCurrent()) this.previewLoadError = "failed";
    } finally {
      if (isCurrent()) this.previewLoading = false;
    }
  }

  async askQuestion(question: string) {
    this.chosen.settle();
    this.#clearAnalysis();
    const requestId = this.#analysisPollRequestId;
    /** Another chat partner or period can be chosen when the answer comes. */
    const isCurrent = () => requestId === this.#analysisPollRequestId;
    this.asking = true;
    this.question = question;

    try {
      const response = await this.#eneo.analytics.insights.ask({
        ...periodQuery(this.chosen.value),
        chatPartner: this.#chatPartner,
        question,
        processingMode: "auto",
        onAnswer: (answer) => {
          if (isCurrent()) this.answer += answer;
        }
      });
      if (!isCurrent()) return;

      if (response?.isAsync && response?.jobId) {
        this.analysisJobId = response.jobId;
        this.analysisJobStatus = response.status ?? "queued";
        await this.#pollAnalysisJob(response.jobId, isCurrent);
      } else {
        this.analysisJobStatus = response?.status ?? "completed";
        this.answer = response.answer;
      }
    } catch {
      if (!isCurrent()) return;
      this.analysisJobStatus = "failed";
      this.analysisJobError = "failed";
    } finally {
      if (isCurrent()) this.asking = false;
    }
  }

  async #pollAnalysisJob(jobId: string, isCurrent: () => boolean): Promise<void> {
    for (let attempt = 0; attempt < 120; attempt += 1) {
      const status = await this.#eneo.analytics.insights.getJobStatus({ jobId });
      if (!isCurrent()) return;
      this.analysisJobStatus = status.status ?? "processing";

      if (status.status === "completed") {
        this.answer = status.answer ?? "";
        this.analysisJobError = null;
        return;
      }

      if (status.status === "failed") {
        this.analysisJobError = status.error ?? "Failed to generate insights.";
        return;
      }

      await new Promise((resolve) => setTimeout(resolve, 1000));
      if (!isCurrent()) return;
    }

    this.analysisJobStatus = "failed";
    this.analysisJobError = "Insights generation timed out. Please try again.";
  }
}

export const [getInsightsService, initInsightsService] = createClassContext(
  "Insights service",
  InsightsService
);
