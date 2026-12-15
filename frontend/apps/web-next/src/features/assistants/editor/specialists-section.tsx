import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { Selector } from "@astryxdesign/core/Selector";
import { TextArea } from "@astryxdesign/core/TextArea";
import { useEffect, useRef, useState } from "react";
import { useLocale, useTranslations } from "use-intl";
import { revealProblems } from "@/components/composites/field-problem";
import { SettingsGroup, SettingsRow } from "@/components/composites/settings-rows";
import { useAutosave } from "@/components/composites/use-autosave";
import { useSpace } from "@/features/spaces/use-space";
import { specialistAvailability } from "@eneo/eneo-js/assistants/specialist-publication";
import { availabilityNotice, specialistSpace } from "../specialist-publication";
import { useUpdateAssistant, type Assistant, type AssistantUpdate } from "./use-assistant";

type SpecialistAction = "save" | "remove";

export function SpecialistsSection({
  assistant,
  supportsTools
}: {
  assistant: Pick<Assistant, "id" | "name" | "permissions" | "specialists">;
  supportsTools: boolean;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const announce = useAnnounce();
  const { space } = useSpace();
  const update = useUpdateAssistant(assistant.id);
  const autosave = useAutosave("specialists");
  const [selected, setSelected] = useState("");
  const [description, setDescription] = useState("");
  const [submitted, setSubmitted] = useState(false);
  const [pendingAction, setPendingAction] = useState<SpecialistAction | null>(null);
  const picker = useRef<HTMLButtonElement>(null);
  const form = useRef<HTMLFormElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const saved = assistant.specialists ?? [];
  // A visible saved link remains editable even when it is absent from the picker catalog.
  const candidates = new Map(
    saved.map((item) => [item.id, { name: item.handle, description: item.default_description }])
  );
  const catalog = space.applications?.assistants.items ?? [];
  for (const item of catalog) {
    if (item.id !== assistant.id)
      candidates.set(item.id, { name: item.name, description: item.description });
  }
  const candidate = candidates.get(selected);
  const member = saved.find((item) => item.id === selected);
  // Show the consequence before adding a draft or removing the last published link.
  const draftIds = new Set(
    catalog.filter((item) => item.published === false).map((item) => item.id)
  );
  const nextLinks = member
    ? saved.filter((item) => item.id !== selected)
    : candidate
      ? [...saved, { id: selected }]
      : saved;
  const editable = assistant.permissions?.includes("edit");
  const onlyDrafts =
    candidate &&
    supportsTools &&
    !space.personal &&
    nextLinks.length > 0 &&
    nextLinks.every(({ id }) => draftIds.has(id));
  const required = !candidate?.description?.trim();
  const invalid = required && !description.trim();
  const publicationSpace = specialistSpace(space);
  const isDraft = (id: string) => !space.personal && draftIds.has(id);
  const notice = availabilityNotice(
    specialistAvailability(
      saved.map(({ id }) => id),
      publicationSpace,
      supportsTools
    ),
    assistant.name,
    t,
    locale
  );
  // The banner describes a lasting state, so it has no live region; a notice
  // that appears or changes while the page is open is announced instead.
  const shownNotice = useRef(notice);
  useEffect(() => {
    if (notice && notice !== shownNotice.current) announce(notice);
    shownNotice.current = notice;
  }, [notice, announce]);

  function select(id: string) {
    setSelected(id);
    setDescription(saved.find((item) => item.id === id)?.user_description ?? "");
    setSubmitted(false);
  }

  async function persist(
    action: SpecialistAction,
    specialists: NonNullable<AssistantUpdate["specialists"]>
  ) {
    if (pendingAction) return;
    if (action === "save" && invalid) {
      revealProblems(() => setSubmitted(true), field.current);
      return;
    }
    setPendingAction(action);
    try {
      const result = await autosave(() => update.mutateAsync({ specialists }));
      if (result !== undefined) {
        if (form.current?.contains(document.activeElement)) picker.current?.focus();
        select("");
      }
    } finally {
      setPendingAction(null);
    }
  }

  const members = saved.map(({ id, user_description }) => ({ id, user_description }));
  return (
    <SettingsGroup title={t("specialists")} description={t("specialists_description")}>
      {saved.map((item) => (
        <SettingsRow key={item.id} title={item.handle}>
          <span className="flex flex-wrap items-center gap-2">
            {isDraft(item.id) && <Badge variant="neutral" label={t("draft")} />}
            {item.user_description || item.default_description}
          </span>
        </SettingsRow>
      ))}
      {notice && (
        <SettingsRow>
          <Banner className="wrap-anywhere" status="warning" title={notice} />
        </SettingsRow>
      )}
      {editable && (
        <SettingsRow
          description={
            !supportsTools
              ? t("specialists_need_tool_model")
              : onlyDrafts
                ? t("specialists_all_drafts_warning")
                : t("specialists_depth_note")
          }
        >
          <Selector
            ref={picker}
            label={t("specialists")}
            hasSearch
            value={selected}
            placeholder={t("choose_a_specialist_to_add")}
            isDisabled={pendingAction !== null}
            options={[...candidates].map(([value, { name }]) => ({
              value,
              label: isDraft(value) ? t("specialist_option_draft", { name }) : name
            }))}
            onChange={select}
          />
          {candidate && (
            <form
              ref={form}
              className="flex flex-col gap-3"
              onSubmit={(event) => {
                event.preventDefault();
                const link = { id: selected, user_description: description.trim() || null };
                void persist(
                  "save",
                  member
                    ? members.map((item) => (item.id === selected ? link : item))
                    : [...members, link]
                );
              }}
              noValidate
            >
              <TextArea
                ref={field}
                label={t("specialist_role")}
                description={t("specialist_role_help")}
                value={description}
                onChange={setDescription}
                placeholder={candidate.description ?? undefined}
                isRequired={required}
                isReadOnly={pendingAction !== null}
                status={
                  submitted && invalid
                    ? { type: "error", message: t("specialist_description_required") }
                    : undefined
                }
              />
              <div className="flex flex-wrap gap-2">
                <Button
                  type="submit"
                  variant="primary"
                  isLoading={pendingAction === "save"}
                  isInterruptible
                  label={t(member ? "save" : "add_specialist")}
                />
                {member && (
                  <Button
                    type="button"
                    label={t("remove_specialist")}
                    isLoading={pendingAction === "remove"}
                    isInterruptible
                    onClick={() =>
                      void persist(
                        "remove",
                        members.filter((item) => item.id !== selected)
                      )
                    }
                  />
                )}
              </div>
            </form>
          )}
        </SettingsRow>
      )}
    </SettingsGroup>
  );
}
