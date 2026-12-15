import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslations } from "use-intl";
import { Lock } from "lucide-react";
import { useId, useState } from "react";
import {
  FieldProblem,
  fieldProblemProps,
  revealProblems
} from "@/components/composites/field-problem";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import type { SecurityClassification } from "@/features/admin/security-classifications/security-classifications";
import { browserApi } from "@/lib/api/browser";
import { toastApiError } from "@/lib/api/toast";
import { toast } from "@/lib/toast";
import {
  IMAGE_QUALITIES,
  IMAGE_SIZES,
  type ImageQuality,
  type ImageSize,
  isImageQuality,
  isImageSize,
  useImageOptionLabels
} from "./image-model-options";
import {
  EMBEDDING_FAMILIES,
  HOSTING_REGIONS,
  isEmbeddingFamily,
  isHostingRegion
} from "./model-metadata-options";
import { reasoningEffortLabel } from "@/features/chat/reasoning-effort";
import { modelProvidersQueryOptions, realtimeRefusalKey } from "./model-providers";
import {
  type AdminModel,
  invalidateSpaceLiveText,
  MODELS_KEY,
  type ModelKind,
  updateTenantModel
} from "./models";
import {
  ReasoningLevelList,
  reasoningLevelsPatch,
  storedReasoningLevels
} from "./reasoning-levels";
import {
  isCandidateSetting,
  RERANK_CANDIDATE_FACTOR,
  RERANK_MAX_CANDIDATES
} from "./rerank-model-options";

/** Stored cost is per-token (tiny); the form edits the friendlier per-1M value. */
function perTokenToPerMillion(value: number | string | null | undefined): string {
  if (value == null) return "";
  const n = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(n)) return "";
  return String(Number((n * 1_000_000).toFixed(6)));
}
function perMillionToPerToken(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  return Number.isFinite(n) ? n / 1_000_000 : null;
}
function numericOrNull(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  return Number.isFinite(n) ? n : null;
}
function hasTools(model: AdminModel): model is AdminModel & { supports_tool_calling?: boolean } {
  return "supports_tool_calling" in model;
}

/** Token limits and token prices apply to the kinds priced per token. */
const TOKEN_PRICED: ReadonlySet<ModelKind> = new Set(["completion", "embedding"]);

/**
 * Full metadata edit for a tenant (custom) model: the fields of its kind
 * (token limits and prices, per-minute price, an image model's per-image
 * price and request defaults, or a rerank model's candidate settings) plus
 * hosting, stability and classification.
 */
type EditModelDialogProps = {
  model: AdminModel;
  kind: ModelKind;
  classifications: SecurityClassification[];
  securityEnabled: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
};

export function EditModelDialog(props: EditModelDialogProps) {
  return props.open ? <EditModelForm key={`${props.kind}:${props.model.id}`} {...props} /> : null;
}

function EditModelForm({
  model,
  kind,
  classifications,
  securityEnabled,
  open,
  onOpenChange
}: EditModelDialogProps) {
  const t = useTranslations();
  const queryClient = useQueryClient();
  const imageLabels = useImageOptionLabels();
  // Two forms can be on the page at once (a dialog over another): ids of their own.
  const helpId = useId();
  const realtimeHelpId = `${helpId}-realtime`;
  const realtimeUnavailableId = `${helpId}-realtime-unavailable`;
  const realtimeKeptId = `${helpId}-realtime-kept`;
  const strictToolsHelpId = `${helpId}-strict-tools`;

  const [displayName, setDisplayName] = useState(model.nickname ?? model.name);
  const [litellmName, setLitellmName] = useState(model.name);
  const [description, setDescription] = useState(model.description ?? "");
  const [family, setFamily] = useState(model.family ?? "");
  const [hosting, setHosting] = useState(model.hosting ?? "");
  const [stability, setStability] = useState(model.stability ?? "");
  const hasDefaultToggle = "is_org_default" in model;
  const [isDefault, setIsDefault] = useState(
    "is_org_default" in model && model.is_org_default === true
  );
  const [openSource, setOpenSource] = useState(model.open_source ?? false);
  const [maxInput, setMaxInput] = useState(
    "max_input_tokens" in model
      ? String(model.max_input_tokens ?? "")
      : "max_input" in model
        ? String(model.max_input ?? "")
        : ""
  );
  const [maxOutput, setMaxOutput] = useState(
    "max_output_tokens" in model ? String(model.max_output_tokens ?? "") : ""
  );
  const [dimensions, setDimensions] = useState(
    "dimensions" in model ? String(model.dimensions ?? "") : ""
  );
  const [inputCost, setInputCost] = useState(
    perTokenToPerMillion("input_cost_per_token" in model ? model.input_cost_per_token : undefined)
  );
  const [outputCost, setOutputCost] = useState(
    perTokenToPerMillion("output_cost_per_token" in model ? model.output_cost_per_token : undefined)
  );
  const [costPerMinute, setCostPerMinute] = useState(
    "cost_per_minute" in model ? String(model.cost_per_minute ?? "") : ""
  );
  const [costPerImage, setCostPerImage] = useState(
    "cost_per_image" in model ? String(model.cost_per_image ?? "") : ""
  );
  const [defaultSize, setDefaultSize] = useState<ImageSize>(
    "default_size" in model && isImageSize(model.default_size) ? model.default_size : "auto"
  );
  const [defaultQuality, setDefaultQuality] = useState<ImageQuality>(
    "default_quality" in model && isImageQuality(model.default_quality)
      ? model.default_quality
      : "auto"
  );
  const [candidateFactor, setCandidateFactor] = useState(
    "candidate_factor" in model ? String(model.candidate_factor) : ""
  );
  const [maxCandidates, setMaxCandidates] = useState(
    "max_candidates" in model ? String(model.max_candidates) : ""
  );
  // Out-of-range values are explained at the fields once a save was tried.
  const [saveTried, setSaveTried] = useState(false);
  const candidateProblem = (value: string, bounds: { min: number; max: number }) =>
    kind === "rerank" && saveTried && !isCandidateSetting(value, bounds)
      ? t("form_problem_whole_number_between", bounds)
      : null;
  const factorProblem = candidateProblem(candidateFactor, RERANK_CANDIDATE_FACTOR);
  const capProblem = candidateProblem(maxCandidates, RERANK_MAX_CANDIDATES);
  const tokenProblem = (value: string) =>
    kind === "completion" && (!Number.isInteger(Number(value)) || Number(value) <= 0)
      ? t("provider_form_token_limit_required")
      : null;
  const inputProblem = tokenProblem(maxInput);
  const outputProblem = tokenProblem(maxOutput);
  const [vision, setVision] = useState("vision" in model ? (model.vision ?? false) : false);
  const [reasoning, setReasoning] = useState(
    "reasoning" in model ? (model.reasoning ?? false) : false
  );
  const [tools, setTools] = useState(
    hasTools(model) ? (model.supports_tool_calling ?? false) : false
  );
  // The strict tool-schema declaration belongs to the route (the identifier as
  // submitted) it was made for: another identifier makes it ineffective until
  // declared again, as the server withdraws it when a route moves. An update
  // carries it only when changed here, so an untouched form cannot declare a
  // route nobody assessed or resurrect what the server withdrew meanwhile.
  const [strictRoute, setStrictRoute] = useState(
    "supports_strict_tool_schema" in model && model.supports_strict_tool_schema ? model.name : null
  );
  const [strictTouched, setStrictTouched] = useState(false);
  const strictDeclared = strictRoute !== null && strictRoute === litellmName.trim();
  const storedLevels = storedReasoningLevels("supported_model_kwargs" in model ? model : {});
  const [ownLevels, setOwnLevels] = useState(storedLevels.isOwn);
  // Ticked from the start with what the model offers today, so that taking over
  // the levels changes nothing until a box is touched; none for a model that
  // has none.
  const [levels, setLevels] = useState(storedLevels.levels);
  const [classificationId, setClassificationId] = useState(
    model.security_classification?.id ?? "__none__"
  );
  // Live text: whether the provider can carry it is the backend's answer.
  const savedRealtime = "supports_realtime" in model ? (model.supports_realtime ?? false) : false;
  const [realtime, setRealtime] = useState(savedRealtime);
  const providers = useQuery({
    ...modelProvidersQueryOptions(browserApi),
    enabled: kind === "transcription"
  });
  // A model without a provider cannot carry live text: the backend answers the
  // same for it. Otherwise the provider's own answer, once the list is here.
  const realtimeEligibility =
    model.provider_id == null
      ? "unsupported_provider"
      : providers.data?.find((provider) => provider.id === model.provider_id)?.realtime_eligibility;
  const realtimeRefusal = realtimeRefusalKey(realtimeEligibility);
  // Only turning on a mark that is not saved needs an eligible provider. A mark
  // that is on, saved or only in this form, can always be turned off, and a
  // saved one kept, even when the provider no longer carries live text.
  const realtimeLocked = realtimeEligibility !== "eligible" && !savedRealtime && !realtime;
  // A saved mark the provider cannot carry: say so before the reason.
  const realtimeKeptUnused = savedRealtime && realtimeRefusal !== null;

  const save = useMutation({
    mutationFn: () => {
      const defaultPatch = hasDefaultToggle ? { is_default: isDefault } : {};
      const security_classification =
        securityEnabled && classificationId !== "__none__" ? { id: classificationId } : null;
      if (kind === "embedding") {
        return updateTenantModel(browserApi, "embedding", model.id, {
          display_name: displayName.trim(),
          description: description.trim() || null,
          family: family.trim() || null,
          dimensions: numericOrNull(dimensions),
          max_input: numericOrNull(maxInput),
          hosting: hosting.trim() || null,
          open_source: openSource,
          stability: stability.trim() || null,
          input_cost_per_token: perMillionToPerToken(inputCost),
          output_cost_per_token: perMillionToPerToken(outputCost),
          ...defaultPatch,
          security_classification
        });
      }
      if (kind === "image") {
        return updateTenantModel(browserApi, "image", model.id, {
          display_name: displayName.trim(),
          description: description.trim() || null,
          hosting: hosting.trim() || null,
          open_source: openSource,
          stability: stability.trim() || null,
          cost_per_image: numericOrNull(costPerImage),
          default_size: defaultSize,
          default_quality: defaultQuality,
          ...defaultPatch,
          security_classification
        });
      }
      if (kind === "rerank") {
        return updateTenantModel(browserApi, "rerank", model.id, {
          display_name: displayName.trim(),
          description: description.trim() || null,
          hosting: hosting.trim() || null,
          open_source: openSource,
          stability: stability.trim() || null,
          candidate_factor: Number(candidateFactor),
          max_candidates: Number(maxCandidates),
          ...defaultPatch,
          security_classification
        });
      }
      if (kind === "transcription") {
        return updateTenantModel(browserApi, "transcription", model.id, {
          display_name: displayName.trim(),
          description: description.trim() || null,
          hosting: hosting.trim() || null,
          open_source: openSource,
          stability: stability.trim() || null,
          cost_per_minute: numericOrNull(costPerMinute),
          // Always stated, so turning it off reaches the server too.
          supports_realtime: realtime,
          ...defaultPatch,
          security_classification
        });
      }
      return updateTenantModel(browserApi, "completion", model.id, {
        name: litellmName.trim(),
        display_name: displayName.trim(),
        description: description.trim() || null,
        max_input_tokens: maxInput ? Number(maxInput) : undefined,
        max_output_tokens: maxOutput ? Number(maxOutput) : undefined,
        hosting: hosting.trim() || null,
        open_source: openSource,
        stability: stability.trim() || null,
        input_cost_per_token: perMillionToPerToken(inputCost),
        output_cost_per_token: perMillionToPerToken(outputCost),
        vision,
        reasoning,
        supports_tool_calling: tools,
        ...(strictTouched ? { supports_strict_tool_schema: strictDeclared } : {}),
        ...reasoningLevelsPatch({
          reasoning,
          own: ownLevels,
          levels,
          stored: storedLevels
        }),
        ...defaultPatch,
        security_classification
      });
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: MODELS_KEY });
      if (realtime !== savedRealtime) void invalidateSpaceLiveText(queryClient);
      toast.success(t("model_updated_success"));
      onOpenChange(false);
    },
    onError: (error) => toastApiError(error, t)
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{t("edit_model")}</DialogTitle>
          <DialogDescription>{model.name}</DialogDescription>
        </DialogHeader>
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            const invalidToken = inputProblem
              ? "model-max-input"
              : outputProblem
                ? "model-max-output"
                : null;
            if (invalidToken) {
              revealProblems(() => setSaveTried(true), invalidToken);
              return;
            }
            if (kind === "rerank") {
              const firstInvalid = !isCandidateSetting(candidateFactor, RERANK_CANDIDATE_FACTOR)
                ? "model-candidate-factor"
                : !isCandidateSetting(maxCandidates, RERANK_MAX_CANDIDATES)
                  ? "model-max-candidates"
                  : null;
              if (firstInvalid) {
                revealProblems(() => setSaveTried(true), firstInvalid);
                return;
              }
            }
            if (!save.isPending) save.mutate();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="model-litellm-name">{t("model_identifier")}</Label>
            <Input
              id="model-litellm-name"
              value={litellmName}
              onChange={(event) => setLitellmName(event.target.value)}
              readOnly={kind !== "completion"}
              required
            />
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor="model-display-name">{t("display_name")}</Label>
            <Input
              id="model-display-name"
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
              required
            />
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor="model-description">{t("description")}</Label>
            <Textarea
              id="model-description"
              value={description}
              rows={3}
              maxLength={500}
              onChange={(event) => setDescription(event.target.value)}
            />
          </div>

          <div className="grid grid-cols-2 gap-4">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="model-family">{t("model_family")}</Label>
              {kind === "embedding" ? (
                <>
                  <Select
                    value={family || "__none__"}
                    onValueChange={(value) => isEmbeddingFamily(value) && setFamily(value)}
                  >
                    <SelectTrigger
                      id="model-family"
                      className="w-full"
                      aria-describedby="model-family-help"
                    >
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {!isEmbeddingFamily(family) && (
                        <SelectItem value={family || "__none__"} disabled>
                          {family || t("none")}
                        </SelectItem>
                      )}
                      {EMBEDDING_FAMILIES.map((value) => (
                        <SelectItem key={value} value={value}>
                          {t(`model_family_${value}`)}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <p id="model-family-help" className="text-muted-foreground text-xs">
                    {t("model_family_help")}
                  </p>
                </>
              ) : (
                <Input id="model-family" value={family} readOnly />
              )}
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="model-hosting">{t("hosting_region")}</Label>
              <Select
                value={hosting || "__none__"}
                onValueChange={(value) => {
                  if (value === "__none__") setHosting("");
                  else if (isHostingRegion(value)) setHosting(value);
                }}
              >
                <SelectTrigger id="model-hosting" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__none__">{t("none")}</SelectItem>
                  {hosting && !isHostingRegion(hosting) && (
                    <SelectItem value={hosting} disabled>
                      {hosting}
                    </SelectItem>
                  )}
                  {HOSTING_REGIONS.map((value) => (
                    <SelectItem key={value} value={value}>
                      {t(`hosting_${value}`)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-4">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="model-stability">{t("stability")}</Label>
              <Input
                id="model-stability"
                value={stability}
                onChange={(event) => setStability(event.target.value)}
              />
            </div>
            <Label className="flex items-center justify-between gap-2 self-end font-normal">
              {t("open_source")}
              <Switch checked={openSource} onCheckedChange={setOpenSource} />
            </Label>
          </div>

          {TOKEN_PRICED.has(kind) && (
            <div className="grid grid-cols-2 gap-4">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="model-max-input">{t("max_input_tokens")}</Label>
                <Input
                  id="model-max-input"
                  type="number"
                  min={kind === "completion" ? undefined : 0}
                  step="any"
                  inputMode="numeric"
                  value={maxInput}
                  onChange={(event) => setMaxInput(event.target.value)}
                  {...fieldProblemProps("model-max-input", saveTried ? inputProblem : null)}
                />
                <FieldProblem id="model-max-input" problem={saveTried ? inputProblem : null} />
              </div>
              {kind === "completion" ? (
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="model-max-output">{t("max_output_tokens")}</Label>
                  <Input
                    id="model-max-output"
                    type="number"
                    step="any"
                    inputMode="numeric"
                    value={maxOutput}
                    onChange={(event) => setMaxOutput(event.target.value)}
                    {...fieldProblemProps("model-max-output", saveTried ? outputProblem : null)}
                  />
                  <FieldProblem id="model-max-output" problem={saveTried ? outputProblem : null} />
                </div>
              ) : (
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="model-dimensions">{t("dimensions")}</Label>
                  <Input
                    id="model-dimensions"
                    type="number"
                    min={0}
                    inputMode="numeric"
                    value={dimensions}
                    onChange={(event) => setDimensions(event.target.value)}
                  />
                </div>
              )}
            </div>
          )}

          {kind === "transcription" && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="model-cost-minute">{t("cost_per_minute")}</Label>
              <Input
                id="model-cost-minute"
                type="number"
                min={0}
                step="any"
                inputMode="decimal"
                value={costPerMinute}
                onChange={(event) => setCostPerMinute(event.target.value)}
              />
            </div>
          )}

          {kind === "transcription" && (
            <div className="flex flex-col gap-1.5">
              <Label className="flex items-center justify-between gap-2 font-normal">
                {t("live_transcription_support")}
                {/* Locked rather than disabled: it stays in the tab order, so a
                    keyboard or screen reader user reaches it and hears why. The
                    lock dims the thumb and the track colour, not the switch: the
                    switch draws the focus ring, which keeps its full contrast. */}
                <Switch
                  checked={realtime}
                  onCheckedChange={(next) => {
                    if (!realtimeLocked) setRealtime(next);
                  }}
                  aria-disabled={realtimeLocked || undefined}
                  className="aria-disabled:data-[state=unchecked]:bg-input/50 aria-disabled:cursor-not-allowed aria-disabled:*:opacity-50"
                  aria-describedby={[
                    realtimeHelpId,
                    realtimeKeptUnused && realtimeKeptId,
                    realtimeRefusal && realtimeUnavailableId
                  ]
                    .filter(Boolean)
                    .join(" ")}
                />
              </Label>
              <p id={realtimeHelpId} className="text-muted-foreground text-xs">
                {t("live_transcription_help")}
              </p>
              {realtimeKeptUnused && (
                <p id={realtimeKeptId} className="text-muted-foreground text-xs">
                  {t("live_text_kept_unused_hint")}
                </p>
              )}
              {realtimeRefusal && (
                <p
                  id={realtimeUnavailableId}
                  className="text-muted-foreground flex items-start gap-1.5 text-xs"
                >
                  <Lock aria-hidden="true" className="mt-px size-3 shrink-0" />
                  <span>{t(realtimeRefusal)}</span>
                </p>
              )}
            </div>
          )}

          {kind === "image" && (
            <>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="model-cost-image">{t("cost_per_image")}</Label>
                <Input
                  id="model-cost-image"
                  type="number"
                  min={0}
                  step="any"
                  inputMode="decimal"
                  value={costPerImage}
                  aria-describedby="model-cost-image-help"
                  onChange={(event) => setCostPerImage(event.target.value)}
                />
                <p id="model-cost-image-help" className="text-muted-foreground text-xs">
                  {t("cost_per_image_help")}
                </p>
              </div>
              {/* The request defaults the image tool uses when the assistant does not ask. */}
              <div className="grid grid-cols-2 gap-4">
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="model-default-size">{t("image_default_size")}</Label>
                  <Select
                    value={defaultSize}
                    onValueChange={(value) => isImageSize(value) && setDefaultSize(value)}
                  >
                    <SelectTrigger
                      id="model-default-size"
                      className="w-full"
                      aria-describedby="model-default-size-help"
                    >
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {IMAGE_SIZES.map((size) => (
                        <SelectItem key={size} value={size}>
                          {imageLabels.size(size)}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <p id="model-default-size-help" className="text-muted-foreground text-xs">
                    {t("image_default_size_help")}
                  </p>
                </div>
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="model-default-quality">{t("image_default_quality")}</Label>
                  <Select
                    value={defaultQuality}
                    onValueChange={(value) => isImageQuality(value) && setDefaultQuality(value)}
                  >
                    <SelectTrigger
                      id="model-default-quality"
                      className="w-full"
                      aria-describedby="model-default-quality-help"
                    >
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {IMAGE_QUALITIES.map((quality) => (
                        <SelectItem key={quality} value={quality}>
                          {imageLabels.quality(quality)}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <p id="model-default-quality-help" className="text-muted-foreground text-xs">
                    {t("image_default_quality_help")}
                  </p>
                </div>
              </div>
            </>
          )}

          {kind === "rerank" && (
            <>
              {/* step="any": whole numbers and the range are checked on save, at the field. */}
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="model-candidate-factor">{t("rerank_candidate_factor")}</Label>
                <Input
                  id="model-candidate-factor"
                  type="number"
                  step="any"
                  inputMode="numeric"
                  value={candidateFactor}
                  onChange={(event) => setCandidateFactor(event.target.value)}
                  {...fieldProblemProps(
                    "model-candidate-factor",
                    factorProblem,
                    "model-candidate-factor-help"
                  )}
                />
                <FieldProblem id="model-candidate-factor" problem={factorProblem} />
                <p id="model-candidate-factor-help" className="text-muted-foreground text-xs">
                  {t("rerank_candidate_factor_help")}
                </p>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="model-max-candidates">{t("rerank_max_candidates")}</Label>
                <Input
                  id="model-max-candidates"
                  type="number"
                  step="any"
                  inputMode="numeric"
                  value={maxCandidates}
                  onChange={(event) => setMaxCandidates(event.target.value)}
                  {...fieldProblemProps(
                    "model-max-candidates",
                    capProblem,
                    "model-max-candidates-help"
                  )}
                />
                <FieldProblem id="model-max-candidates" problem={capProblem} />
                <p id="model-max-candidates-help" className="text-muted-foreground text-xs">
                  {t("rerank_max_candidates_help")}
                </p>
              </div>
            </>
          )}

          {TOKEN_PRICED.has(kind) && (
            <div className="grid grid-cols-2 gap-4">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="model-input-cost">{t("input_cost_per_token")}</Label>
                <Input
                  id="model-input-cost"
                  type="number"
                  min={0}
                  step="any"
                  inputMode="decimal"
                  value={inputCost}
                  aria-describedby="model-input-cost-help"
                  onChange={(event) => setInputCost(event.target.value)}
                />
                <p id="model-input-cost-help" className="text-muted-foreground text-xs">
                  {t("input_cost_per_token_help")}
                </p>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="model-output-cost">{t("output_cost_per_token")}</Label>
                <Input
                  id="model-output-cost"
                  type="number"
                  min={0}
                  step="any"
                  inputMode="decimal"
                  value={outputCost}
                  aria-describedby="model-output-cost-help"
                  onChange={(event) => setOutputCost(event.target.value)}
                />
                <p id="model-output-cost-help" className="text-muted-foreground text-xs">
                  {t("output_cost_per_token_help")}
                </p>
              </div>
            </div>
          )}

          {securityEnabled && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="model-security-classification">{t("security_classification")}</Label>
              <Select value={classificationId} onValueChange={setClassificationId}>
                <SelectTrigger id="model-security-classification" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__none__">{t("none")}</SelectItem>
                  {classifications.map((classification) => (
                    <SelectItem key={classification.id} value={classification.id}>
                      {classification.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}

          {kind === "completion" && (
            <fieldset className="flex flex-col gap-3">
              <legend className="text-muted-foreground mb-1 text-xs font-semibold tracking-wider uppercase">
                {t("capabilities")}
              </legend>
              <Label className="flex items-center justify-between gap-2 font-normal">
                {t("capability_vision")}
                <Switch checked={vision} onCheckedChange={setVision} />
              </Label>
              <Label className="flex items-center justify-between gap-2 font-normal">
                {t("reasoning")}
                <Switch checked={reasoning} onCheckedChange={setReasoning} />
              </Label>
              {reasoning && (
                <div className="flex flex-col gap-3 ps-4">
                  <Label className="flex items-center justify-between gap-2 font-normal">
                    {t("model_reasoning_levels_own")}
                    <Switch
                      checked={ownLevels}
                      onCheckedChange={setOwnLevels}
                      aria-describedby={ownLevels ? undefined : "model-reasoning-levels-help"}
                    />
                  </Label>
                  {ownLevels ? (
                    <ReasoningLevelList value={levels} onChange={setLevels} />
                  ) : (
                    <p id="model-reasoning-levels-help" className="text-muted-foreground text-xs">
                      {!storedLevels.isOwn && storedLevels.levels.length > 0
                        ? t("model_reasoning_levels_auto_now", {
                            levels: storedLevels.levels
                              .map((level) => reasoningEffortLabel(level, t))
                              .join(", ")
                          })
                        : t("model_reasoning_levels_auto")}
                    </p>
                  )}
                </div>
              )}
              <Label className="flex items-center justify-between gap-2 font-normal">
                {t("model_label_tool_calling")}
                <Switch checked={tools} onCheckedChange={setTools} />
              </Label>
              <div className="flex flex-col gap-1.5">
                <Label className="flex items-center justify-between gap-2 font-normal">
                  {t("strict_tool_schema_support")}
                  <Switch
                    checked={strictDeclared}
                    onCheckedChange={(declared) => {
                      setStrictRoute(declared ? litellmName.trim() : null);
                      setStrictTouched(true);
                    }}
                    aria-describedby={strictToolsHelpId}
                  />
                </Label>
                <p id={strictToolsHelpId} className="text-muted-foreground text-xs">
                  {t("strict_tool_schema_help")}
                </p>
              </div>
            </fieldset>
          )}

          {hasDefaultToggle && (
            <Label className="flex items-center justify-between gap-2 font-normal">
              {t("set_as_default_model")}
              <Switch checked={isDefault} onCheckedChange={setIsDefault} />
            </Label>
          )}

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              {t("cancel")}
            </Button>
            {/* Busy, it stays enabled so it keeps focus; a second submit is ignored. */}
            <Button type="submit" aria-busy={save.isPending || undefined}>
              {save.isPending ? t("saving") : t("save")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
