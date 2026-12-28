<!--
    Copyright (c) 2024 Sundsvalls Kommun
-->

<script lang="ts">
  import { IconLoadingSpinner } from "@eneo/icons/loading-spinner";
  import { IconSparkles } from "@eneo/icons/sparkles";
  import { IconSendArrow } from "@eneo/icons/send-arrow";
  import { Markdown } from "$lib/components/markdown/index.js";
  import { Button } from "$lib/components/ui/button/index.js";
  import CopyButton from "$lib/components/CopyButton.svelte";
  import { goto } from "$app/navigation";
  import { page } from "$app/stores";
  import { getEneo } from "$lib/core/Eneo";
  import type { Assistant } from "@eneo/eneo-js";
  import type { CalendarDate } from "@internationalized/date";
  import { m } from "$lib/paraglide/messages";
  import { tick } from "svelte";

  const eneo = getEneo();

  export let assistant: Assistant;
  export let includeFollowups: boolean;
  export let timeframe: { start: CalendarDate; end: CalendarDate };

  let question = "";
  let loadingAnswer = false;

  const NOT_ANSWERED = "_NO_QUESTION_ASKED_";
  let message = { question: "", answer: NOT_ANSWERED, conversations: "" };

  /** Those that a question is about. */
  $: conversations = `${timeframe.start}|${timeframe.end}|${includeFollowups}`;
  $: if (message.answer !== NOT_ANSWERED && message.conversations !== conversations) {
    // To be asked again, about those that are chosen now.
    question ||= message.question;
    void tick().then(fitTextarea);
    clearAnswer();
  }

  /** Also one that is on its way. */
  function clearAnswer() {
    message = { question: "", answer: NOT_ANSWERED, conversations: "" };
    loadingAnswer = false;
  }

  async function askQuestion() {
    const trimmedQuestion = question.trim();
    if (trimmedQuestion === "") {
      return;
    }

    const asked = { question: trimmedQuestion, answer: "", conversations };
    message = asked;
    loadingAnswer = true;
    question = "";
    textarea.style.height = "auto";

    try {
      const inclusiveEnd = timeframe.end.add({ days: 1 }).toString();
      const { answer } = await eneo.analytics.ask({
        assistant: { id: assistant.id },
        options: {
          includeFollowups,
          start: timeframe.start.toString(),
          end: inclusiveEnd
        },
        question: trimmedQuestion,
        onAnswer: (token) => {
          if (message === asked) message.answer += token;
        }
      });
      if (message === asked) message.answer = answer;
    } catch (e) {
      console.error(e);
      if (message === asked) message.answer = m.error_connecting_to_server();
    }
    if (message === asked) loadingAnswer = false;
  }

  async function openQuestionHistory() {
    const next = new URL($page.url);
    next.searchParams.set("tab", "questions");
    // eslint-disable-next-line svelte/no-navigation-without-resolve -- dynamic URL built from current page URL with mutated search params
    await goto(next.toString(), {
      replaceState: true,
      noScroll: true,
      keepFocus: true
    });
  }

  let textarea: HTMLTextAreaElement;

  function fitTextarea() {
    textarea.style.height = "";
    const scrollHeight = Math.min(textarea.scrollHeight, 200);
    textarea.style.height = scrollHeight > 45 ? scrollHeight + "px" : "auto";
    textarea.style.overflowY = scrollHeight === 200 ? "auto" : "hidden";
  }
</script>

<div class="mx-auto flex w-full max-w-6xl flex-col gap-4 px-6 py-4">
  <form
    class="bg-frosted-glass-primary border-default sticky top-0 z-10 flex w-full flex-col gap-3 rounded-lg border px-4 py-4 shadow-md"
    aria-labelledby="insights_description"
    on:submit|preventDefault={askQuestion}
  >
    <div class="flex items-baseline justify-between gap-3">
      <label for="question" class="text-sm font-semibold tracking-tight"
        >{m.ask_about_insights()}</label
      >
      <span class="text-muted text-[11px]">{m.insights_enter_hint()}</span>
    </div>

    <div
      class="border-default bg-primary flex w-full items-end justify-center gap-1 overflow-clip rounded-lg border p-1"
    >
      <textarea
        aria-label={m.ask_question_about_assistant()}
        placeholder={m.ask_about_insights()}
        bind:this={textarea}
        bind:value={question}
        on:input={fitTextarea}
        on:keydown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            if (!loadingAnswer) {
              void askQuestion();
            }
          }
        }}
        required
        name="question"
        id="question"
        rows="1"
        class="bg-primary ring-default placeholder:text-secondary hover:border-strongest relative min-h-10 flex-grow resize-none overflow-y-auto rounded-md px-4 py-2 text-lg hover:ring-2"
      ></textarea>
      <button
        disabled={loadingAnswer || question.trim() === ""}
        type="submit"
        aria-label={m.submit_your_question()}
        class="bg-accent-default hover:bg-accent-stronger text-on-fill flex h-11 w-11 items-center justify-center rounded-lg p-2 text-lg transition-colors disabled:opacity-50"
      >
        {#if loadingAnswer}
          <IconLoadingSpinner class="animate-spin" />
        {:else}
          <IconSendArrow />
        {/if}
      </button>
    </div>
  </form>

  {#if message.answer === NOT_ANSWERED}
    <div
      class="empty-state border-dimmer flex flex-col items-center justify-center gap-3 rounded-lg border border-dashed px-8 py-16 text-center"
      id="insights_description"
      role="status"
      aria-live="polite"
      style="--delay: 100ms"
    >
      <IconSparkles class="text-accent-default mb-1 size-7 opacity-50" aria-hidden="true" />
      <p class="text-primary text-base font-medium">
        {m.discover_what_users_wanted({ assistant: assistant.name })}
      </p>
      <p class="text-secondary max-w-md text-sm">
        {m.ask_question_about_conversation_history()}
      </p>
    </div>
  {:else}
    <div
      class="answer-card border-default bg-primary rounded-lg border shadow-sm"
      style="--delay: 50ms"
    >
      <div
        class="border-default bg-secondary flex flex-wrap items-center justify-between gap-3 rounded-t-lg border-b px-4 py-3"
      >
        <div class="flex min-w-0 flex-1 items-center gap-2 text-sm font-medium">
          <IconSparkles class="text-accent-default size-4 shrink-0 opacity-60" aria-hidden="true" />
          <span class="truncate">{message.question}</span>
        </div>
        <div class="flex shrink-0 items-center gap-2">
          <CopyButton
            text={message.answer}
            label={m.copy()}
            showLabel
            variant="outline"
            disabled={!message.answer}
          />
          <div class="border-dimmer h-5 w-px border-l" aria-hidden="true"></div>
          <Button variant="outline" onclick={openQuestionHistory}>
            {m.question_history()}
          </Button>
          <Button variant="outline" onclick={clearAnswer}>{m.new_questions()}</Button>
        </div>
      </div>

      <div
        class="prose prose-neutral max-h-[min(65vh,42rem)] overflow-y-auto px-6 pt-4 pr-10 pb-6 text-base [scrollbar-gutter:stable_both-edges]"
        aria-live="polite"
      >
        {#if loadingAnswer && message.answer.length === 0}
          <div class="flex flex-col gap-3 py-2" role="status" aria-live="polite">
            <div class="bg-secondary h-4 w-3/4 animate-pulse rounded"></div>
            <div
              class="bg-secondary h-4 w-full animate-pulse rounded"
              style="animation-delay: 75ms"
            ></div>
            <div
              class="bg-secondary h-4 w-5/6 animate-pulse rounded"
              style="animation-delay: 150ms"
            ></div>
            <div
              class="bg-secondary h-4 w-2/3 animate-pulse rounded"
              style="animation-delay: 225ms"
            ></div>
            <span class="sr-only">{m.loading()}</span>
          </div>
        {/if}
        <Markdown source={message.answer} />
      </div>
    </div>
  {/if}
</div>

<style>
  @keyframes nordic-fade-in {
    from {
      opacity: 0;
      transform: translateY(4px);
    }
    to {
      opacity: 1;
      transform: translateY(0);
    }
  }
  .empty-state,
  .answer-card {
    animation: nordic-fade-in 0.5s cubic-bezier(0.25, 0.46, 0.45, 0.94) both;
    animation-delay: var(--delay, 50ms);
  }
</style>
