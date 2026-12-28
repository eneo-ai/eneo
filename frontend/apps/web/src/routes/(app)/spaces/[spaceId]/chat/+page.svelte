<script lang="ts">
  import { pushState, replaceState } from "$app/navigation";
  import { Page } from "$lib/components/layout/index.js";
  import { getAppContext } from "$lib/core/AppContext.js";
  import { initChatService } from "$lib/features/chat/ChatService.svelte";
  import ConversationView from "$lib/features/chat/components/conversation/ConversationView.svelte";
  import HistoryTable from "$lib/features/chat/components/history/HistoryTable.svelte";
  import AssistantSwitcher from "$lib/features/chat/components/switcher/AssistantSwitcher.svelte";
  import { getChatQueryParams } from "$lib/features/chat/getChatQueryParams.js";
  import { getSpacesManager } from "$lib/features/spaces/SpacesManager";
  import { IconLoadingSpinner } from "@eneo/icons/loading-spinner";
  import { Button } from "$lib/components/ui/button/index.js";
  import { fade } from "svelte/transition";
  import InsightsPage from "./insights/InsightsPage.svelte";
  import { page } from "$app/state";
  import { writable } from "svelte/store";
  import { tick, untrack } from "svelte";
  import { SvelteURL } from "svelte/reactivity";
  import { m } from "$lib/paraglide/messages";
  import { localizeHref } from "$lib/paraglide/runtime";
  import ChatDebugPanel from "$lib/features/chat/components/debug/ChatDebugPanel.svelte";
  import { getAttachmentUrlService } from "$lib/features/attachments/AttachmentUrlService.svelte";
  import { initFilePreview } from "$lib/features/file-preview/FilePreview.svelte";

  const { data: rawData } = $props();
  // +page.ts throws when partnerId is missing, so chatPartner is always set here.
  const data = $derived.by(() => ({ ...rawData, chatPartner: rawData.chatPartner! }));

  const {
    user,
    state: { userInfo }
  } = getAppContext();

  const {
    state: { currentSpace }
  } = getSpacesManager();

  const chat = untrack(() => initChatService(data));
  // Keep the conversation's preview state when moving between chat and history.
  initFilePreview(getAttachmentUrlService());

  const debugAvailable = $derived(
    user.hasPermission("assistant_debug") && chat.partner.type !== "group-chat"
  );

  let currentTab = writable("chat");
  let historyList = $state<HTMLElement>();
  let conversationCount = $state<HTMLElement>();

  async function loadMoreConversations() {
    const rows = () => [...(historyList?.querySelectorAll("tbody tr") ?? [])];
    const shown = rows();
    const loaded = await chat.loadMoreConversations();
    await tick();
    // The button goes away with the last page, and the focus with it. It goes on at the first
    // row that came, wherever it is sorted, or at the count when the filter hides them all.
    if (loaded && !chat.hasMoreConversations && document.activeElement === document.body) {
      const added = rows().find((row) => !shown.includes(row));
      (added?.querySelector("button") ?? conversationCount)?.focus();
    }
  }

  function startNewConversation() {
    chat.whenLeavable(() => {
      chat.newConversation();
      const tab = "chat";
      const nextUrl = `/spaces/${$currentSpace.routeId}/chat/?${getChatQueryParams({ chatPartner: chat.partner, tab })}`;
      // eslint-disable-next-line svelte/no-navigation-without-resolve -- dynamic path with query string
      pushState(nextUrl, {
        conversation: undefined,
        tab
      });
    });
  }

  function partnerEditHref() {
    return localizeHref(
      `/spaces/${$currentSpace.routeId}/${chat.partner.type}s/${chat.partner.id}/edit`
    );
  }

  $effect(() => {
    chat.init(data);

    untrack(() => {
      // If on insights page go to chat page
      if ($currentTab === "insights" && !data.chatPartner.insight_enabled) {
        $currentTab = "chat";
        page.url.searchParams.set("tab", "chat");
        return;
      }

      // If opening default assistant always open chat
      if (data.chatPartner.type === "default-assistant") {
        $currentTab = "chat";
      }
    });
  });

  // The address follows the open conversation without reloading page data or
  // interrupting its stream: one that has just been saved is named, and none is
  // after a new chat or a deletion.
  $effect(() => {
    const sessionId = chat.currentConversation.id;
    if (chat.missingConversation) return;
    untrack(() => {
      // page.url stays as the page was opened. Only the address bar has what was shown since.
      const url = new SvelteURL(location.href);
      if ((url.searchParams.get("session_id") ?? "") === sessionId) return;
      if (sessionId) url.searchParams.set("session_id", sessionId);
      else url.searchParams.delete("session_id");
      // The page has left Insights by itself for an assistant without them.
      if (url.searchParams.has("tab")) url.searchParams.set("tab", $currentTab);
      // A test of drafts has begun or been deleted. It is saved with the conversation, and
      // the chat that follows it is no test.
      url.searchParams.delete("test_specialists");
      // eslint-disable-next-line svelte/no-navigation-without-resolve -- shallow update of the current route's session query
      replaceState(url, { ...page.state, conversation: undefined });
    });
  });

  // Single sync point for the personal chat: keep the chat partner pointed at
  // the canonical default assistant held by SpacesManager. The page loader only
  // snapshots it, so without this the partner (and its model) could drift from
  // what the model picker writes. Same id, so this never resets the open
  // conversation (see ChatService.changeChatPartner).
  $effect(() => {
    const canonical = $currentSpace.default_assistant;
    untrack(() => {
      if (canonical && chat.partner?.type === "default-assistant") {
        chat.changeChatPartner(canonical);
      }
    });
  });
</script>

<svelte:head>
  <title>Eneo.ai – {data.currentSpace.personal ? m.personal() : data.currentSpace.name}</title>
</svelte:head>

{#snippet defaultAssistantWelcomeMessage()}
  <div class="max-w-[640px]">
    <div class="relative">
      <h3 class="b-1 text-2xl font-extrabold">
        {m.hi_firstname({ firstName: $userInfo.firstName })}
      </h3>
      <p class="text-secondary max-w-[50ch] pt-2 pr-20">
        {m.personal_assistant_welcome()}
      </p>
    </div>
  </div>
{/snippet}

{#if data.accessDenied}
  <Page.Root>
    <Page.Header>
      <Page.Title truncate={true} title={m.personal_assistant()}></Page.Title>
    </Page.Header>
    <Page.Main>
      <div class="absolute inset-0 flex flex-col items-center justify-center gap-2 p-4 text-center">
        <h3 class="text-2xl font-extrabold">{m.personal_chat_no_access_title()}</h3>
        <p class="text-secondary max-w-[50ch]">{m.personal_chat_no_access_description()}</p>
      </div>
    </Page.Main>
  </Page.Root>
{:else}
  <ChatDebugPanel {chat} available={debugAvailable}>
    {#snippet children(debugTrigger)}
      <Page.Root tabController={currentTab}>
        <Page.Header>
          {#if chat.partner.type === "default-assistant"}
            <Page.Title truncate={true} title={m.personal_assistant()}></Page.Title>
          {:else}
            <Page.Title
              truncate={true}
              parent={{ href: `/spaces/${$currentSpace.routeId}/assistants` }}
            >
              <AssistantSwitcher></AssistantSwitcher>
            </Page.Title>
          {/if}

          <Page.Tabbar>
            <Page.TabTrigger tab="chat">{m.chat()}</Page.TabTrigger>
            <Page.TabTrigger tab="history">{m.history()}</Page.TabTrigger>
            {#if chat.partner.permissions?.includes("insight_view")}
              <Page.TabTrigger tab="insights">{m.insights()}</Page.TabTrigger>
            {/if}
          </Page.Tabbar>

          <Page.Flex>
            {@render debugTrigger()}
            {#if chat.partner.type !== "default-assistant" && chat.partner.permissions?.includes("edit")}
              <Button variant="ghost" href={partnerEditHref()}>{m.edit()}</Button>
            {/if}
            <Button onclick={startNewConversation}>{m.new_conversation()}</Button>
          </Page.Flex>
        </Page.Header>

        <Page.Main>
          <Page.Tab id="chat">
            {#if chat.currentConversation.test_draft_specialists}
              <p role="status" class="bg-label-dimmer px-4 py-2 text-sm">
                {m.specialists_test_notice()}
              </p>
            {/if}
            <ConversationView
              onNewConversation={startNewConversation}
              children={chat.partner.type === "default-assistant"
                ? defaultAssistantWelcomeMessage
                : undefined}
            ></ConversationView>
          </Page.Tab>

          <Page.Tab id="history">
            {#await data.initialHistory}
              <!-- TODO: This has some delay on it as the underlying table is delayed in updating its rows, so we cover it up during that time. -->
              <div
                class="bg-primary absolute inset-0 z-[100] flex items-center justify-center"
                out:fade={{ delay: 250, duration: 100 }}
              >
                <IconLoadingSpinner class="animate-spin"></IconLoadingSpinner>
              </div>
            {/await}

            <div bind:this={historyList}>
              <HistoryTable
                onConversationLoaded={(conversation) => {
                  const tab = "chat";
                  const nextUrl = `/spaces/${$currentSpace.routeId}/chat/?${getChatQueryParams({ chatPartner: chat.partner, conversation, tab })}`;
                  // eslint-disable-next-line svelte/no-navigation-without-resolve -- dynamic path with query string
                  pushState(nextUrl, {
                    conversation,
                    tab
                  });
                }}
              />
            </div>

            <div class="text-secondary flex-col pt-8 pb-12">
              <div class="flex flex-col items-center justify-center gap-2">
                {#if chat.hasMoreConversations}
                  <!-- Not disabled while it loads: that would take the keyboard's place in the page. -->
                  <Button
                    variant="outline"
                    class="border-accent-default text-accent-default aria-busy:cursor-wait aria-disabled:opacity-50"
                    aria-busy={chat.loadingMoreConversations}
                    aria-disabled={chat.loadingMoreConversations}
                    onclick={loadMoreConversations}
                  >
                    {#if chat.loadingMoreConversations}
                      <IconLoadingSpinner size="sm" class="motion-safe:animate-spin" />
                    {/if}
                    {m.load_more_conversations()}
                  </Button>
                {/if}
                {#if chat.totalConversations > 0}
                  <p bind:this={conversationCount} tabindex="-1" role="status" aria-live="polite">
                    {chat.hasMoreConversations
                      ? m.loaded_conversations_count({
                          loaded: chat.loadedConversations.length,
                          total: chat.totalConversations
                        })
                      : m.loaded_all_conversations({ total: chat.totalConversations })}
                  </p>
                {/if}
              </div>
            </div>
          </Page.Tab>

          <Page.Tab id="insights">
            {#if chat.partner.permissions?.includes("insight_view")}
              {#if page.state.tab === "insights" || page.url.searchParams.get("tab") === "insights"}
                <InsightsPage></InsightsPage>
              {/if}
            {:else}
              <div class="absolute inset-0 flex items-center justify-center">
                {m.no_insights_available_for_this_chat()}
              </div>
            {/if}
          </Page.Tab>
        </Page.Main>
      </Page.Root>
    {/snippet}
  </ChatDebugPanel>
{/if}
