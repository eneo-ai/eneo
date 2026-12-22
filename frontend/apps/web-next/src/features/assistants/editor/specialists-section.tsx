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
import { useEditorField } from "@/features/spaces/resource-editor";
import { useSpace } from "@/features/spaces/use-space";
import { specialistAvailability } from "@eneo/eneo-js/assistants/specialist-publication";
import { availabilityNotice, specialistSpace } from "../specialist-publication";
import type { Assistant, AssistantUpdate } from "./use-assistant";

type SpecialistAction = "apply" | "remove";

export function SpecialistsSection({
  assistant,
  supportsTools,
  savedModelSupportsTools = supportsTools
}: {
  assistant: Pick<Assistant, "id" | "name" | "permissions" | "specialists">;
  /** Of the chosen model, saved or not. */
  supportsTools: boolean;
  /** Ordinary chats run on the saved model, so the warning about them follows it. */
  savedModelSupportsTools?: boolean;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const announce = useAnnounce();
  const { space } = useSpace();
  const [selected, setSelected] = useState("");
  const [description, setDescription] = useState("");
  const [submitted, setSubmitted] = useState(false);
  const picker = useRef<HTMLButtonElement>(null);
  const form = useRef<HTMLFormElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const { value: links, setValue } = useEditorField({
    key: "specialists",
    value: assistant.specialists ?? [],
    equals: (a, b) =>
      a.length === b.length &&
      a.every(
        (item, i) => item.id === b[i]?.id && item.user_description === b[i]?.user_description
      ),
    patch: (items) => ({
      specialists: items.map(({ id, user_description }) => ({ id, user_description }))
    })
  });
  // A visible link remains editable even when it is absent from the picker catalog.
  const candidates = new Map(
    links.map((item) => [item.id, { name: item.handle, description: item.default_description }])
  );
  const catalog = space.applications?.assistants.items ?? [];
  for (const item of catalog) {
    if (item.id !== assistant.id)
      candidates.set(item.id, { name: item.name, description: item.description });
  }
  const candidate = candidates.get(selected);
  const member = links.find((item) => item.id === selected);
  // Show the consequence before adding a draft or removing the last published link.
  const draftIds = new Set(
    catalog.filter((item) => item.published === false).map((item) => item.id)
  );
  const nextLinks = member
    ? links.filter((item) => item.id !== selected)
    : candidate
      ? [...links, { id: selected }]
      : links;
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
      links.map(({ id }) => id),
      publicationSpace,
      savedModelSupportsTools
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
    setDescription(links.find((item) => item.id === id)?.user_description ?? "");
    setSubmitted(false);
  }

  function apply(
    action: SpecialistAction,
    specialists: NonNullable<AssistantUpdate["specialists"]>
  ) {
    if (action === "apply" && invalid) {
      revealProblems(() => setSubmitted(true), field.current);
      return;
    }
    setValue(
      specialists.map(({ id, user_description }) => {
        const existing = links.find((s) => s.id === id);
        const candidate = candidates.get(id);
        return {
          ...existing,
          id,
          user_description,
          handle: existing?.handle ?? candidate?.name ?? id,
          default_description: existing?.default_description ?? candidate?.description
        };
      })
    );
    if (form.current?.contains(document.activeElement)) picker.current?.focus();
    select("");
  }

  const members = links.map(({ id, user_description }) => ({ id, user_description }));
  return (
    <SettingsGroup title={t("specialists")} description={t("specialists_description")}>
      {links.map((item) => (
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
                apply(
                  "apply",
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
                  label={t(member ? "apply" : "add_specialist")}
                />
                {member && (
                  <Button
                    type="button"
                    label={t("remove_specialist")}
                    onClick={() =>
                      apply(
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
