import type { ChatComposerToken, ChatComposerTrigger } from "@astryxdesign/core/Chat";
import { IconButton } from "@astryxdesign/core/IconButton";
import { Text } from "@astryxdesign/core/Text";
import { createStaticSource, type SearchableItem } from "@astryxdesign/core/Typeahead";
import { AtSign } from "lucide-react";
import { useTranslations } from "use-intl";
import { useCallback, useMemo, useState } from "react";
import type { ChatReferences, ComposerInsert } from "@/features/chat/chat-references";
import type { EneoUIMessage } from "@/lib/chat/types";
import type { FlowPublic } from "../editor/step-types";
import { SketchOutline } from "../flow-diagram-dialog";
import { flowSketch, proposalDiagram } from "../flow-sketch";
import {
  messageToolCalls,
  type ToolCallRecord
} from "@/features/chat/side-panel/message-tool-calls";
import { isFlowsToolCall } from "./flows-tool-call";
import { stepLabel } from "../flow-labels";
import { referenceComponents, referenceRemarkPlugins } from "./answer-references";
import { ReferencePill, ReferencePillButton, referenceLabel } from "./reference-pill";
import { SketchInstructions, hasSketchRequest } from "./sketch-request";
import { referencePlainText } from "./reference-text";
import {
  RUN_CHOICES,
  referenceChoices,
  referencesIn,
  stepReference,
  valueOf,
  type Reference,
  type ReferenceChoice
} from "./references";

type Flow = Pick<FlowPublic, "steps" | "metadata_json">;
type ChoiceItem = SearchableItem<{ choice: ReferenceChoice; group: string }>;

function askedForSketch(message?: EneoUIMessage) {
  return (
    message?.role === "user" &&
    message.parts.some((part) => part.type === "text" && hasSketchRequest(part.text))
  );
}

function isSketchResult(call: ToolCallRecord) {
  return (
    call.toolName === "sketch_flow" &&
    call.isInternal === true &&
    isFlowsToolCall(call) &&
    call.state === "output-available" &&
    call.resultStatus === "succeeded" &&
    call.approved !== false
  );
}

function toReference(choice: ReferenceChoice, flow: Flow): Reference {
  if (choice.kind === "step") {
    return stepReference(choice.step.id!, choice.step.user_description?.trim() || "", flow);
  }
  return valueOf(choice.token, flow);
}

/** A row of the reference menu: the pill as it will look, and what it is. */
function ReferenceRow({ choice, flow }: { choice: ReferenceChoice; flow: Flow }) {
  const t = useTranslations();
  return (
    <span className="flex min-w-0 items-center gap-2">
      <ReferencePill reference={toReference(choice, flow)} />
      <Text type="supporting" size="sm" className="truncate">
        {choice.kind === "run"
          ? t("flows_chat_reference_item_run")
          : choice.kind === "step"
            ? t("flows_chat_reference_item_step")
            : choice.what.type === "field"
              ? t("flows_chat_reference_item_field")
              : choice.what.type === "text"
                ? t("flows_chat_reference_item_text")
                : t("flows_chat_reference_item_structured")}
      </Text>
    </span>
  );
}

/**
 * The flow chat's references: typing "@" (or the "Referera" button) lists
 * every step and the values it produces, grouped by step; a pick becomes a
 * pill in the field and travels as `@[Name](step:<id>)` or `{{…}}`; the
 * same references are pills in sent questions and in answers. Render inside
 * a FlowReferencesProvider, which the pills read the flow from.
 */
export function useFlowChatReferences(
  flow: Flow,
  history: EneoUIMessage[],
  allowSketchQuestions = false
): {
  /** For the ChatView. */
  references: ChatReferences;
  /** For FlowReferences around it: the composer on screen, or null. */
  composer: ComposerInsert | null;
  sketchCardFor: (call: ToolCallRecord) => React.ReactNode;
} {
  const t = useTranslations();

  const items = useMemo<ChoiceItem[]>(
    () =>
      [...referenceChoices(flow), ...RUN_CHOICES].map((choice) => ({
        id: choice.raw,
        // What the row's pill says.
        label: referenceLabel(toReference(choice, flow), flow, t),
        auxiliaryData: {
          choice,
          group:
            choice.kind === "run" ? t("flows_chat_reference_group_run") : stepLabel(choice.step, t)
        }
      })),
    [flow, t]
  );

  const triggers = useMemo<ChatComposerTrigger[]>(
    () => [
      {
        character: "@",
        searchSource: createStaticSource(items, {
          keywords: (item) => {
            const { choice } = item.auxiliaryData!;
            if (choice.kind === "run") return [choice.token];
            return [
              choice.step.user_description ?? "",
              // "steg 1", "step_1" and "1" find the step as well as its name.
              stepLabel(choice.step, t),
              `step_${choice.step.step_order}`,
              String(choice.step.step_order),
              choice.kind === "value" ? choice.token : "",
              choice.kind === "value" && choice.what.type === "field" ? choice.what.field : ""
            ].filter(Boolean);
          }
        }),
        hasMultiWordQuery: true,
        menuLabel: t("flows_chat_reference_menu"),
        emptySearchText: t("flows_chat_reference_empty"),
        loadingText: t("flows_chat_reference_searching"),
        renderItem: (item) => (
          <ReferenceRow choice={(item as ChoiceItem).auxiliaryData!.choice} flow={flow} />
        ),
        onSelect: (item) => {
          const { choice } = (item as ChoiceItem).auxiliaryData!;
          return {
            value: choice.raw,
            render: () => <ReferencePill reference={toReference(choice, flow)} />
          };
        }
      }
    ],
    [items, flow, t]
  );

  // The old button included an instruction only in the first question.
  // Keep the following saved revisions until the chat moves to the tool.
  const legacyAnswers = useMemo(() => {
    const ids = new Set<string>();
    let requested = false;
    for (const message of history) {
      if (askedForSketch(message)) requested = true;
      if (message.role !== "assistant" || !requested) continue;
      if (messageToolCalls(message).some(isSketchResult)) requested = false;
      else ids.add(message.id);
    }
    return ids;
  }, [history]);

  const request = t("flows_chat_sketch_request");
  const tokens = useCallback(
    (text: string): ChatComposerToken[] => {
      const result: ChatComposerToken[] = referencesIn(text, flow).map((reference) => ({
        value: reference.raw,
        render: () => <ReferencePillButton reference={reference} />
      }));
      if (text.includes(request))
        result.push({
          value: request,
          render: () => <SketchInstructions request={request} sent />
        });
      return result;
    },
    [flow, request]
  );

  const headerActions = useCallback(
    (input: ComposerInsert) => (
      <IconButton
        label={t("flows_chat_reference_button")}
        icon={<AtSign aria-hidden="true" />}
        variant="ghost"
        size="sm"
        onClick={() => input.insertText("@")}
      />
    ),
    [t]
  );

  // The chat's composer, for the reference card's "Infoga i meddelandet".
  const [composer, setComposer] = useState<ComposerInsert | null>(null);
  // A proposal's numbers do not refer to saved steps. A follow-up only
  // inserts editable text, without sending it or enabling edits.
  const ask = useMemo(
    () =>
      allowSketchQuestions && composer
        ? (text: string) => {
            composer.startLineAtEnd();
            composer.insertText(text);
          }
        : undefined,
    [allowSketchQuestions, composer]
  );

  function sketchCardFor(call: ToolCallRecord) {
    if (!isSketchResult(call)) return null;
    const diagram = proposalDiagram(call.structuredContent?.steps, t);
    return diagram ? (
      <SketchOutline diagram={diagram} ask={ask} />
    ) : (
      <Text>{t("flows_chat_sketch_unavailable")}</Text>
    );
  }

  const references = useMemo<ChatReferences>(
    () => ({
      triggers,
      tokens,
      plainText: (text) =>
        referencePlainText(text.replaceAll(request, t("flows_chat_sketch_label")), flow, t),
      remarkPlugins: referenceRemarkPlugins,
      components: referenceComponents,
      answerPreview: (text, answer, previous) => {
        // A restored draft can still send the old instruction. Prefer a tool card if present.
        if (!legacyAnswers.has(answer.id) && !askedForSketch(previous)) return null;
        if (messageToolCalls(answer).some(isSketchResult)) return null;
        const sketch = flowSketch(text, t);
        if (!sketch) return null;
        return {
          before: sketch.before,
          content: <SketchOutline diagram={sketch.diagram} ask={ask} />
        };
      },
      headerActions,
      onComposer: setComposer
    }),
    [triggers, tokens, headerActions, flow, t, ask, request, legacyAnswers]
  );
  return { references, composer, sketchCardFor };
}
