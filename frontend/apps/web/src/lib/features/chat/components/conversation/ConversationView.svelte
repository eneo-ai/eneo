<script lang="ts">
  import { conversationUploadGroups } from "../../conversationUploads";
  import { opensFilePanel } from "../../toolFileInputs";
  import { getEneo } from "$lib/core/Eneo";
  import {
    initAttachmentManager,
    matchesUpload
  } from "$lib/features/attachments/AttachmentManager";
  import { getAttachmentRulesStore } from "$lib/features/attachments/getAttachmentRules";
  import { toStore } from "svelte/store";
  import AttachmentDropArea from "$lib/features/attachments/components/AttachmentDropArea.svelte";
  import { getAttachmentUrlService } from "$lib/features/attachments/AttachmentUrlService.svelte";
  import {
    getFilePreview,
    initFilePreview,
    type DocumentExport,
    type DocumentSaver
  } from "$lib/features/file-preview/FilePreview.svelte";
  import { previewKindOf, type PreviewFile } from "$lib/features/file-preview/previewKind";
  import FilePreviewLayout from "$lib/features/file-preview/components/FilePreviewLayout.svelte";
  import GroupChatDeprecationNotice from "$lib/features/group-chats/components/GroupChatDeprecationNotice.svelte";
  import { IconArrowDownToLine } from "@eneo/icons/arrow-down-to-line";
  import { Markdown } from "$lib/components/markdown/index.js";
  import Message from "./Message.svelte";
  import ChatComposer from "./ChatComposer.svelte";
  import { fade } from "svelte/transition";
  import * as Tooltip from "$lib/components/ui/tooltip/index.js";
  import * as AlertDialog from "$lib/components/ui/alert-dialog/index.js";
  import { getChatService } from "../../ChatService.svelte";
  import { documentOf, editedPassage } from "../../documentVersions";
  import { chatCapabilityAvailable } from "../../chatCapabilities";
  import { initMcpAppPane } from "../../mcp-apps/McpAppPane.svelte";
  import McpAppPanel from "../../mcp-apps/McpAppPanel.svelte";
  import {
    appViewCalls,
    appViewSubject,
    appViewTitle,
    findAppCall,
    toolCallsOf
  } from "../../mcp-apps/mcpApps";
  import type { PanelContents } from "$lib/features/file-preview/panelContents";
  import { getAppContext } from "$lib/core/AppContext";
  import { onDestroy, untrack, type Snippet } from "svelte";
  import { beforeNavigate } from "$app/navigation";
  import { followConversationScroll } from "../../followConversationScroll";
  import { m } from "$lib/paraglide/messages";

  type Props = {
    children?: Snippet;
    onNewConversation?: () => void;
  };

  let { children, onNewConversation }: Props = $props();

  const chat = getChatService();
  const uploadGroups = $derived(conversationUploadGroups(chat.currentConversation.messages ?? []));
  const uploads = $derived(uploadGroups.flatMap((group) => group.files));
  const { user } = getAppContext();
  // Only the people who can edit a group chat can act on the newer way;
  // the same permission shows the page's Edit button.
  const showGroupChatNotice = $derived(
    chat.partner.type === "group-chat" && (chat.partner.permissions?.includes("edit") ?? false)
  );

  // Validate uploads client-side against the backend's per-format size limits
  // (and the partner model's vision support) so oversized or unsupported files
  // are rejected instantly with a clear message instead of silently failing the
  // server-side request. Group-chat partners have no completion_model, so vision
  // formats are simply omitted from the accepted set. Images are also accepted
  // when image generation is available: the model can hand them to the image
  // tool as reference images even without seeing them itself.
  const attachmentRules = getAttachmentRulesStore(
    toStore(() => {
      const partner = chat.partner;
      const completion_model =
        partner && "completion_model" in partner ? partner.completion_model : null;
      return {
        completion_model,
        acceptsImageAttachments:
          completion_model?.vision === true ||
          chatCapabilityAvailable(partner, user, "image_generation")
      };
    })
  );
  initAttachmentManager({
    eneo: getEneo(),
    options: {
      rules: attachmentRules,
      inlineErrors: true,
      // A file sent earlier in this conversation is attached again as it is,
      // without another upload.
      findExisting: (file) => uploads.find((uploaded) => matchesUpload(file, uploaded))
    }
  });

  // Every file in the conversation opens in one preview panel beside the
  // messages. Reuse page-owned state across chat/history tabs when available;
  // otherwise the conversation owns it.
  const filePreview = getFilePreview() ?? initFilePreview(getAttachmentUrlService());

  // The panel follows the conversation: a previewed file that is no longer
  // among the messages (another conversation or assistant was opened) closes,
  // and a quote taken from such a file is dropped from the composer.
  $effect(() => {
    const previewedId = filePreview.file?.id;
    const quotedId = filePreview.quote?.fileId;
    if (!previewedId && !quotedId) return;
    const present = (fileId: string | undefined) =>
      (chat.currentConversation.messages ?? []).some(
        (message) =>
          message.files?.some((file) => file.id === fileId) ||
          message.generated_files?.some((file) => file.id === fileId)
      );
    // Edits to a file that has left the conversation have nowhere to be
    // saved; whoever opened the other conversation asked about them first.
    if (previewedId && !present(previewedId)) {
      untrack(() => {
        filePreview.dropEdits();
        filePreview.close();
      });
    }
    if (quotedId && !present(quotedId)) filePreview.quote = null;
  });

  // The panel follows the answer being written. A document draft shows
  // there while the assistant writes it, and a file created in the live turn
  // (typically the revision of the document on show) takes the panel over, so
  // an edit is seen without reopening anything. Files of a conversation loaded
  // from history are only noted, never opened.
  $effect(() => {
    const streaming = chat.askQuestion.isLoading;
    untrack(() => (streaming ? filePreview.beginAnswer() : filePreview.endDraft()));
  });
  $effect(() => {
    const draft = chat.writingDocument;
    if (draft) untrack(() => filePreview.write(draft));
  });
  // A Markdown document the assistant made here can be handed over as Word or
  // PDF: the assistant's own document tool renders it, when it has one.
  const eneo = getEneo();
  function documentExport(file: PreviewFile): DocumentExport | null {
    const sessionId = chat.currentConversation.id;
    if (!sessionId || previewKindOf(file) !== "markdown") return null;
    if (chat.documents.versionsOf(file.id).length === 0) return null;
    return {
      availability: () =>
        eneo.conversations.getDocumentExportAvailability({ sessionId, fileId: file.id }),
      exportAs: (format) =>
        eneo.conversations.exportDocument({ sessionId, fileId: file.id, format })
    };
  }
  // A reader's edit of such a document is saved as its next version, which
  // joins the conversation like a version the assistant made.
  function documentSaver(file: PreviewFile): DocumentSaver | null {
    const sessionId = chat.currentConversation.id;
    if (!sessionId || previewKindOf(file) !== "markdown") return null;
    if (chat.documents.versionsOf(file.id).length === 0) return null;
    return {
      save: async (content) => {
        const version = await eneo.conversations.saveDocumentVersion({
          sessionId,
          fileId: file.id,
          content
        });
        // The request can finish after another conversation has opened.
        if (chat.currentConversation.id === sessionId) chat.addGeneratedFile(version);
        return version;
      }
    };
  }
  // Leaving the conversation would lose unsaved edits to a document. Another
  // conversation opened on this page waits for the reader's answer in the
  // panel; on a reload or a closed tab the browser asks with its own dialog.
  // A document still being written is cut off by it, and nothing of a
  // half-written document is kept, so the reader is asked about that first.
  let pendingLeave = $state<(() => void) | null>(null);
  chat.leaveGuard = (leave) => {
    const proceed = () => filePreview.beforeLeaving(leave);
    if (chat.writingDocument) pendingLeave = proceed;
    else proceed();
  };
  // The document was finished while the question stood: nothing to ask about.
  $effect(() => {
    if (!chat.writingDocument) pendingLeave = null;
  });
  function stopWritingAndLeave() {
    const proceed = pendingLeave;
    pendingLeave = null;
    proceed?.();
  }
  onDestroy(() => {
    chat.leaveGuard = null;
  });
  beforeNavigate((navigation) => {
    if (!filePreview.unsaved) return;
    if (navigation.type === "leave" || !confirm(m.unsaved_changes_warning())) {
      navigation.cancel();
    }
  });

  // A tool call of the answer being written.
  type LiveToolCall = Parameters<typeof chat.generatedFileIdsOf>[0] & {
    arguments?: Record<string, unknown> | null;
    purpose?: string | null;
  };
  let newestFileId = "";
  $effect(() => {
    const streaming = chat.askQuestion.isLoading;
    const newest = chat.currentConversation.messages
      ?.at(-1)
      ?.generated_files?.findLast((file) => file.id && filePreview.canPreview(file));
    if (!newest || newest.id === newestFileId) return;
    if (!streaming) {
      newestFileId = newest.id;
      return;
    }
    // Files arrive before their final tool metadata. Wait until their producer
    // is known so hidden analysis exports never replace the user's preview.
    const last = chat.currentConversation.messages?.at(-1) as
      { mcp_tool_calls?: LiveToolCall[] } | undefined;
    const call = last?.mcp_tool_calls?.find((made) =>
      chat.generatedFileIdsOf(made).includes(newest.id)
    );
    if (!call) return;
    newestFileId = newest.id;
    if (!opensFilePanel(call)) return;
    // A call for a Word or PDF file leaves its text as a Markdown document
    // too. That document is what the panel shows; the file is its download.
    const made = chat.generatedFileIdsOf(call);
    const document =
      documentOf(
        (chat.currentConversation.messages?.at(-1)?.generated_files ?? []).filter(
          (file) => made.includes(file.id) && filePreview.canPreview(file)
        )
      ) ?? newest;
    untrack(() => {
      const changed = editedPassage(call?.arguments);
      filePreview.arrive(
        document,
        changed ? { text: changed, locator: null } : null,
        call.tool_call_id
      );
    });
  });

  let scrollContainer = $state<HTMLDivElement>();
  let messageContainer = $state<HTMLDivElement>();
  let inputContainer = $state<HTMLDivElement>();
  let showScrollToBottom = $state(false);
  let scrollFollower: ReturnType<typeof followConversationScroll> | undefined;

  const scrollToBottom = () => scrollFollower?.toBottom();

  $effect(() => {
    const container = scrollContainer;
    const messages = messageContainer;
    const input = inputContainer;
    // A newly opened conversation starts at its latest message.
    const conversationId = chat.currentConversation.id;
    void conversationId;
    if (!container || !input) return;
    const follower = untrack(() =>
      followConversationScroll(
        container,
        [messages, input].filter((element): element is HTMLDivElement => !!element),
        (away) => {
          showScrollToBottom = away;
        }
      )
    );
    scrollFollower = follower;
    return () => {
      follower.destroy();
      if (scrollFollower === follower) scrollFollower = undefined;
    };
  });

  // An interactive tool view that asks for more room shares the panel with
  // the file preview. The view covers the file, which is shown again when the
  // view closes; a file that is opened sends the view back to its answer.
  const appPane = initMcpAppPane(filePreview);
  // The preview can outlive this conversation view; a cover must not.
  onDestroy(() => appPane.close());
  // Like a previewed file, a view follows the conversation it belongs to: one
  // whose call is gone (another conversation was opened), or was stopped, closes.
  $effect(() => {
    const shownId = appPane.callId;
    if (!shownId) return;
    if (!findAppCall(chat.currentConversation.messages, shownId)) {
      untrack(() => appPane.close());
    }
  });
  // So does text quoted from a view.
  $effect(() => {
    const quotedCall = filePreview.quote?.viewCallId;
    if (quotedCall && !findAppCall(chat.currentConversation.messages, quotedCall)) {
      filePreview.quote = null;
    }
  });
  // A view of a new answer may take the panel again, even if the reader
  // closed it during the previous one.
  $effect(() => {
    if (chat.askQuestion.isLoading) untrack(() => appPane.beginAnswer());
  });

  // What the panel's title lists to switch between: the views that can be
  // shown there, newest first, and the conversation's documents and uploads.
  const panelContents = $derived<PanelContents>({
    views: (chat.currentConversation.messages ?? [])
      .flatMap((message) => appViewCalls(toolCallsOf(message)))
      .filter((call) => appPane.offered.has(call.tool_call_id))
      .reverse()
      .map((call) => ({
        id: call.tool_call_id,
        title: appViewTitle(call),
        subject: appViewSubject(call),
        shown: appPane.callId === call.tool_call_id,
        open: () => appPane.open(call.tool_call_id)
      })),
    documents: chat.documents.documents,
    uploads: uploadGroups
  });

  let isDragging = $state(false);
</script>

{#snippet appPanel(onoverview: (() => void) | undefined)}
  <McpAppPanel pane={appPane} preview={filePreview} contents={panelContents} {onoverview} />
{/snippet}

<FilePreviewLayout
  preview={filePreview}
  versionsOf={(file) => chat.documents.versionsOf(file.id)}
  exportOf={documentExport}
  saverOf={documentSaver}
  contents={panelContents}
  occupant={{
    shown: appPane.shown,
    label: m.mcp_app_view_title(),
    close: () => appPane.close(),
    panel: appPanel
  }}
>
  <div class="flex h-full min-h-0 min-w-0 flex-col">
    <!-- svelte-ignore a11y_no_static_element_interactions -->
    <div
      class="md:stable-gutter relative flex min-h-0 flex-1 flex-col overflow-y-auto"
      id="session-view-container"
      bind:this={scrollContainer}
      ondragenter={(event) => {
        event.preventDefault();
        // Files dropped while a message is in flight would be lost with the
        // sent batch, so the drop area stays closed until the reply is in.
        if (chat.askQuestion.isLoading) return;
        isDragging = true;
      }}
    >
      {#if chat.missingConversation}
        <!-- The URL named a conversation that no longer exists. The partner is
             still here, so this stays a notice inside a usable chat, not an
             error page. -->
        <p
          role="status"
          class="border-default bg-secondary text-primary mx-4 mt-4 shrink-0 rounded-lg border p-4 text-sm md:mx-8 md:mt-8"
        >
          {m.conversation_missing()}
        </p>
      {/if}
      {#if showGroupChatNotice}
        <div class="shrink-0 px-4 pt-4 md:px-8 md:pt-8">
          <GroupChatDeprecationNotice variant="line" class="mx-auto w-full max-w-[71ch]" />
        </div>
      {/if}
      {#if chat.currentConversation.messages && chat.currentConversation.messages.length > 0}
        <div
          class="flex flex-grow flex-col gap-2 p-4 md:p-8"
          aria-live="polite"
          id="session-message-container"
          bind:this={messageContainer}
        >
          <!-- Keyed by object identity: streamed messages are mutated in place and
             the approval-race message keeps an empty id forever, so neither the
             index nor the id is a stable key. Identity keying keeps stateful
             children (MCP app iframes) mounted across list shifts. -->
          {#each chat.currentConversation.messages as message, idx (message)}
            <Message
              {message}
              isLast={idx === chat.currentConversation.messages.length - 1}
              isLoading={chat.askQuestion.isLoading}
            ></Message>
          {/each}
        </div>
      {:else if !chat.hasCompletionModel}
        <div class="flex flex-grow items-center justify-center">
          <p class="text-secondary max-w-[50ch] text-center text-sm">
            {m.no_completion_model_description()}
          </p>
        </div>
      {:else if children}
        <div class="flex flex-grow flex-col items-center justify-center">
          {@render children?.()}
        </div>
      {:else}
        <div class="flex flex-grow items-center justify-center">
          <div class="text-primary max-h-[80%] max-w-[50ch] overflow-x-auto">
            <Markdown
              class="flex flex-col items-center justify-center gap-4 *:m-0 [&_p]:text-center"
              source={"description" in chat.partner && chat.partner.description
                ? chat.partner.description
                : m.assistant_placeholder({ name: chat.partner?.name ?? "" })}
            ></Markdown>
          </div>
        </div>
      {/if}
      <div
        id="session-input-container"
        bind:this={inputContainer}
        class="sticky inset-x-0 bottom-0 flex flex-col items-center justify-end gap-2 bg-gradient-to-b from-transparent to-[var(--background-primary)] p-0 backdrop-blur-sm md:gap-4 md:p-6 md:pt-0"
      >
        {#if showScrollToBottom}
          <div transition:fade={{ duration: 150 }} class="absolute -top-12">
            <Tooltip.Root>
              <Tooltip.Trigger
                class="border-stronger bg-primary ring-default hover:bg-secondary flex gap-1 rounded-full border px-1.5 py-1.5 shadow-lg ring-offset-0 hover:ring-2"
                aria-label={m.scroll_to_bottom()}
                onclick={scrollToBottom}
                ><IconArrowDownToLine></IconArrowDownToLine></Tooltip.Trigger
              >
              <Tooltip.Content>{m.scroll_to_bottom()}</Tooltip.Content>
            </Tooltip.Root>
          </div>
        {/if}
        <ChatComposer {scrollToBottom} {onNewConversation}></ChatComposer>
      </div>
    </div>
  </div>
</FilePreviewLayout>
<AlertDialog.Root
  open={pendingLeave !== null}
  onOpenChange={(open) => {
    if (!open) pendingLeave = null;
  }}
>
  <AlertDialog.Content>
    <AlertDialog.Header>
      <AlertDialog.Title>{m.chat_leave_while_writing_title()}</AlertDialog.Title>
      <AlertDialog.Description>{m.chat_leave_while_writing_description()}</AlertDialog.Description>
    </AlertDialog.Header>
    <AlertDialog.Footer>
      <AlertDialog.Cancel onclick={() => (pendingLeave = null)}
        >{m.chat_leave_while_writing_stay()}</AlertDialog.Cancel
      >
      <AlertDialog.Action onclick={stopWritingAndLeave}
        >{m.chat_leave_while_writing_confirm()}</AlertDialog.Action
      >
    </AlertDialog.Footer>
  </AlertDialog.Content>
</AlertDialog.Root>
{#if isDragging}
  <AttachmentDropArea bind:isDragging label={m.drop_files_here_conversation()} inlineErrors />
{/if}

<style></style>
