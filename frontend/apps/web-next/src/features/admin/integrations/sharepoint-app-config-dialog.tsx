import {
  createSharePointSetupFixtureConfig,
  maskSharePointFixtureSecret,
  SHAREPOINT_SETUP_FIXTURE_TEST_ERROR
} from "@eneo/eneo-js/integrations/sharepoint-fixture";
import {
  DemoScenarioPicker,
  setupScenarios,
  type SetupScenario
} from "@/features/integrations/sharepoint-demo";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { Link } from "@astryxdesign/core/Link";
import { RadioList, RadioListItem } from "@astryxdesign/core/RadioList";
import { Text } from "@astryxdesign/core/Text";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { TriangleAlert } from "lucide-react";
import { useLocale, useTranslations } from "use-intl";
import { useId, useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { KEYBOARD } from "@/components/astryx/keyboard-hints";
import { TextInput } from "@/components/astryx/text-input";
import {
  ConfirmedSecretInput,
  confirmedSecretProblem
} from "@/components/composites/confirmed-secret-input";
import { revealProblems } from "@/components/composites/field-problem";
import { LoadingState } from "@/components/composites/loading-state";
import { blockingError, ListError, RefreshError } from "@/components/composites/query-state";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle
} from "@/components/ui/dialog";
import { integrationCallbackUrl } from "@/features/integrations/callback-message";
import { browserApi } from "@/lib/api/browser";
import { getErrorMessage, unwrap } from "@/lib/api/errors";
import type { Schema } from "@/lib/api/models";
import { toastApiError } from "@/lib/api/toast";
import { docsUrl } from "@/lib/docs";
import { useSecretMutation } from "@/lib/api/use-secret-mutation";
import { toast } from "@/lib/toast";
import {
  SHAREPOINT_APP_KEY,
  type SharePointApp,
  sharepointAppQueryOptions,
  useSharePointConflict
} from "./integrations";
import { followServiceAccountSignIn, toastSignInError } from "./service-account-sign-in";
import {
  classifyMicrosoftAuthError,
  MicrosoftErrorDetails,
  microsoftErrorText,
  SharePointAuthBadge,
  testFailureMessage,
  useServiceAccountReauthentication,
  useStoredSharePointConnectionTest
} from "./sharepoint-connection-health";

type AuthMethod = "service_account" | "tenant_app";
type TestResult = Schema<"TenantAppTestResult">;

/**
 * A connection test's outcome. A failure leads with what to do about the
 * Microsoft error when it is a known one, the raw message behind "Tekniska
 * detaljer". The outcome is announced where the test ran, so the banner has
 * no live region of its own.
 */
function ConnectionTestResult({
  result,
  successTitle
}: {
  result: TestResult;
  successTitle: string;
}) {
  const t = useTranslations();
  if (result.success) {
    return (
      <Banner status="success" title={successTitle} description={result.details || undefined} />
    );
  }
  const message = testFailureMessage(result);
  return (
    <Banner
      status="error"
      title={t("connection_failed")}
      description={microsoftErrorText(t, message, "") || undefined}
      collapsible={false}
    >
      {classifyMicrosoftAuthError(message) ? (
        <MicrosoftErrorDetails message={message} />
      ) : undefined}
    </Banner>
  );
}

function ConfigRow({
  label,
  children,
  mono
}: {
  label: string;
  children: ReactNode;
  mono?: boolean;
}) {
  // Label above value on a narrow screen, so a long id keeps the dialog's width.
  return (
    <div className="grid grid-cols-1 items-baseline gap-x-4 gap-y-0.5 sm:grid-cols-[11rem_minmax(0,1fr)]">
      <dt className="text-ax-text-secondary">{label}</dt>
      <dd className={mono ? "min-w-0 font-mono text-xs break-all" : "min-w-0 break-words"}>
        {children}
      </dd>
    </div>
  );
}

/** A lasting condition worth knowing before acting; it says nothing new, so no live region. */
function CautionNote({ children }: { children: ReactNode }) {
  return (
    <div className="bg-ax-warning-muted rounded-ax-element flex items-start gap-2 p-3 text-sm">
      <TriangleAlert className="text-ax-warning mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <p>{children}</p>
    </div>
  );
}

/** The saved app: what it is, a test of the stored sign-in and, for a service account, a new sign-in. */
function CurrentConfiguration({
  config,
  onConflict,
  simulate
}: {
  config: SharePointApp;
  onConflict: () => void;
  simulate?: (action: "test" | "reauthenticate") => TestResult;
}) {
  const t = useTranslations();
  const headingId = useId();
  const testHintId = useId();
  const reauthHintId = useId();
  const [simulatedResult, setSimulatedResult] = useState<TestResult | null>(null);
  const storedTest = useStoredSharePointConnectionTest();
  const reauth = useServiceAccountReauthentication(config.configuration_revision, onConflict);
  // Stays busy after success: the browser is on its way to Microsoft.
  const result = simulate ? simulatedResult : storedTest.result;
  const redirecting = reauth.isPending || reauth.isSuccess;

  return (
    <div className="flex flex-col gap-4">
      <section
        aria-labelledby={headingId}
        className="border-ax-border rounded-ax-container flex flex-col gap-3 border p-4"
      >
        <Heading level={3} id={headingId} className="text-sm">
          {t("current_configuration")}
        </Heading>
        <dl className="flex flex-col gap-2 text-sm">
          <ConfigRow label={t("auth_method")}>
            {config.auth_method === "service_account"
              ? t("service_account_option")
              : t("tenant_app_option")}
          </ConfigRow>
          <ConfigRow label={t("client_id")} mono>
            {config.client_id}
          </ConfigRow>
          <ConfigRow label={t("client_secret")} mono>
            {config.client_secret_masked}
          </ConfigRow>
          <ConfigRow label={t("tenant_id_or_domain")}>{config.tenant_domain}</ConfigRow>
          {config.service_account_email ? (
            <ConfigRow label={t("service_account_email")}>{config.service_account_email}</ConfigRow>
          ) : null}
          <ConfigRow label={t("status")}>
            <Badge
              variant={config.is_active ? "success" : "error"}
              label={config.is_active ? t("active") : t("inactive")}
            />
          </ConfigRow>
          <ConfigRow label={t("sharepoint_credentials")}>
            <SharePointAuthBadge config={config} />
          </ConfigRow>
        </dl>
      </section>

      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <Button
            label={t("sharepoint_health_test_title")}
            isLoading={storedTest.runTest.isPending}
            isInterruptible
            aria-describedby={testHintId}
            onClick={() => {
              if (simulate) setSimulatedResult(simulate("test"));
              else if (!storedTest.runTest.isPending) storedTest.runTest.mutate();
            }}
          />
          <Text type="supporting" id={testHintId} className="min-w-0 flex-[1_1_14rem]">
            {t("sharepoint_stored_connection_description")}
          </Text>
        </div>
        {result ? (
          <ConnectionTestResult
            result={result}
            successTitle={t("sharepoint_stored_connection_ok")}
          />
        ) : null}
      </div>

      {config.auth_method === "service_account" ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <Button
            label={redirecting ? t("redirecting") : t("sharepoint_reauth_with_microsoft")}
            isLoading={redirecting}
            isInterruptible
            aria-describedby={reauthHintId}
            onClick={() => {
              if (simulate) setSimulatedResult(simulate("reauthenticate"));
              else if (!redirecting) reauth.mutate();
            }}
          />
          <Text type="supporting" id={reauthHintId} className="min-w-0 flex-[1_1_14rem]">
            {t("sharepoint_reauth_description")}
          </Text>
        </div>
      ) : null}
    </div>
  );
}

/**
 * The SharePoint app: the saved configuration with its test, re-sign-in,
 * a new client secret and the way to delete it; or, before there is one, the
 * method (service account, recommended, or tenant app), the app's
 * credentials and the step that saves them (Microsoft sign-in, or a save
 * after an optional test).
 */
export function SharePointAppConfigDialog({
  open,
  onOpenChange,
  onRequestDelete,
  demo
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onRequestDelete: (revision: string) => void;
  demo?: {
    scenario: SetupScenario;
    setScenario: (scenario: SetupScenario) => void;
    onConnected: () => void;
    sourceHref: string;
  };
}) {
  const t = useTranslations();
  const locale = useLocale();
  const announce = useAnnounce();
  const queryClient = useQueryClient();
  const configQuery = useQuery({
    ...sharepointAppQueryOptions(browserApi),
    enabled: open && !demo
  });
  const [demoConfig, setDemoConfig] = useState<SharePointApp | null>(() =>
    demo?.scenario === "configured"
      ? createSharePointSetupFixtureConfig({ authMethod: "service_account" })
      : null
  );
  // A background refetch must not retarget a secret already being edited.
  const [editing, setEditing] = useState<SharePointApp | null>(null);
  const config = editing ?? (demo ? demoConfig : configQuery.data);
  const handleConflict = useSharePointConflict();
  const isPending = !demo && configQuery.isPending;
  const loadFailed = !demo && blockingError(configQuery);

  const [authMethod, setAuthMethod] = useState<AuthMethod>("service_account");
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [clientSecretConfirmation, setClientSecretConfirmation] = useState("");
  const [tenantDomain, setTenantDomain] = useState("");
  const updatingSecret = editing !== null;
  const [submitted, setSubmitted] = useState(false);
  const [testResult, setTestResult] = useState<TestResult | null>(null);
  const clientIdRef = useRef<HTMLInputElement>(null);
  const secretRef = useRef<HTMLInputElement>(null);
  const secretConfirmationRef = useRef<HTMLInputElement>(null);
  const tenantDomainRef = useRef<HTMLInputElement>(null);
  const updateSecretRef = useRef<HTMLButtonElement>(null);
  // Which draft test counts: a close, another method or an edited field makes a pending one moot.
  const draftRun = useRef(0);

  const invalidate = () => queryClient.invalidateQueries({ queryKey: SHAREPOINT_APP_KEY });
  const clientIdProblem = clientId.trim() ? null : t("required_field");
  const tenantDomainProblem = tenantDomain.trim() ? null : t("required_field");
  const secretProblem = confirmedSecretProblem({
    value: clientSecret,
    confirmation: clientSecretConfirmation,
    isRequired: true
  });
  // Only spaces is no secret either.
  const secretBlank = clientSecret !== "" && clientSecret.trim() === "";
  const shown = (problem: string | null) => (submitted ? problem : null);
  function clearClientSecret() {
    setClientSecret("");
    setClientSecretConfirmation("");
    setSubmitted(false);
  }

  function forgetDraftTest() {
    draftRun.current += 1;
    setTestResult(null);
  }

  function changeOpen(next: boolean) {
    if (!next) {
      clearClientSecret();
      setEditing(null);
      forgetDraftTest();
    }
    onOpenChange(next);
  }

  // The button pressed disappears, so focus moves to what replaced it: the
  // new secret's field, and back to "Byt klienthemlighet" once the fields go.
  function startUpdatingSecret() {
    flushSync(() => {
      clearClientSecret();
      setEditing(config ?? null);
    });
    secretRef.current?.focus();
  }

  function stopUpdatingSecret() {
    flushSync(() => {
      setEditing(null);
      clearClientSecret();
    });
    updateSecretRef.current?.focus();
  }

  /**
   * Shows the problems at their fields and moves focus to the first (the
   * fields in order: the client ID, the secret and its confirmation, the
   * tenant); false while there is one. Only the secret when it is replaced.
   */
  function checkFields(): boolean {
    const firstProblem =
      !config && clientIdProblem
        ? clientIdRef
        : secretProblem === "required" || secretBlank
          ? secretRef
          : secretProblem === "mismatch"
            ? secretConfirmationRef
            : !config && tenantDomainProblem
              ? tenantDomainRef
              : null;
    if (!firstProblem) return true;
    revealProblems(() => setSubmitted(true), firstProblem.current);
    return false;
  }

  // The variable is the run it belongs to (see draftRun).
  const draftTest = useMutation<TestResult, Error, number>({
    mutationFn: () =>
      unwrap(
        browserApi.POST("/api/v1/admin/sharepoint/app/test", {
          body: {
            client_id: clientId.trim(),
            client_secret: clientSecret,
            tenant_domain: tenantDomain.trim()
          }
        })
      ),
    onMutate: () => setTestResult(null),
    onSuccess: (result, run) => {
      if (run !== draftRun.current) return;
      setTestResult(result);
      announce(
        result.success
          ? t("connection_successful")
          : microsoftErrorText(t, testFailureMessage(result), t("connection_failed"))
      );
    },
    onError: (error, run) => {
      if (run !== draftRun.current) return;
      const message = getErrorMessage(error, t);
      setTestResult({ success: false, error_message: message });
      announce(message);
    }
  });

  // The body holds the client secret.
  const save = useSecretMutation({
    mutationFn: (body: Schema<"TenantSharePointAppCreate">) =>
      unwrap(browserApi.POST("/api/v1/admin/sharepoint/app", { body })),
    onSuccess: () => {
      toast.success(t("sharepoint_app_configured_successfully"));
      void invalidate();
      clearClientSecret();
      setEditing(null);
      setTestResult(null);
      onOpenChange(false);
    },
    onError: (error) => {
      if (handleConflict(error)) changeOpen(false);
      else toastApiError(error, t);
    }
  });

  const startOAuth = useMutation({
    mutationFn: () =>
      unwrap(
        browserApi.POST("/api/v1/admin/sharepoint/service-account/auth/start", {
          body: {
            redirect_uri: integrationCallbackUrl(),
            client_id: clientId.trim(),
            client_secret: clientSecret,
            tenant_domain: tenantDomain.trim()
          }
        })
      ),
    onSuccess: (start) => followServiceAccountSignIn(start, t),
    onError: (error) => {
      if (handleConflict(error)) changeOpen(false);
      else toastSignInError(error, t);
    }
  });
  // Stays busy after success: the browser is on its way to Microsoft.
  const signingIn = startOAuth.isPending || startOAuth.isSuccess;

  function testDemoConnection(action: "test" | "reauthenticate" = "test"): TestResult {
    const outcome =
      demo?.scenario === "connection_error"
        ? { success: false, error_message: SHAREPOINT_SETUP_FIXTURE_TEST_ERROR }
        : { success: true, details: t("sharepoint_setup_fixture_test_success_details") };
    if (action === "reauthenticate" && outcome.success) demo?.onConnected();
    setDemoConfig((current) =>
      current
        ? {
            ...current,
            auth_status: outcome.success ? "ok" : "error",
            last_auth_error: outcome.error_message ?? null
          }
        : current
    );
    announce(
      outcome.success
        ? t("connection_successful")
        : microsoftErrorText(t, outcome.error_message, t("connection_failed"))
    );
    return outcome;
  }

  function saveCredentials() {
    if (save.isPending || signingIn || !checkFields()) return;
    if (demo) {
      if (demo.scenario === "connection_error") {
        setTestResult(testDemoConnection());
        return;
      }
      setDemoConfig(
        config
          ? { ...config, client_secret_masked: maskSharePointFixtureSecret(clientSecret) }
          : createSharePointSetupFixtureConfig({ authMethod, clientId, tenantDomain, clientSecret })
      );
      demo.onConnected();
      clearClientSecret();
      setEditing(null);
      setTestResult(null);
      toast.success(t("sharepoint_fixture_simulated_saved"));
    } else if (!config && authMethod === "service_account") {
      startOAuth.mutate();
    } else {
      save.mutate({
        ...(config && { expected_revision: config.configuration_revision }),
        client_id: config?.client_id ?? clientId.trim(),
        client_secret: clientSecret,
        tenant_domain: config?.tenant_domain ?? tenantDomain.trim()
      });
    }
  }

  const loaded = !isPending && !loadFailed;

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogContent className="overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>
            {t(demo ? "sharepoint_setup_fixture_dialog_title" : "configure_sharepoint_app_title")}
          </DialogTitle>
          {loaded && !config ? (
            <>
              <DialogDescription>{t("sharepoint_app_config_description")}</DialogDescription>
              <Link
                href={docsUrl(
                  "guides/sharepoint-integration",
                  locale,
                  "creating-a-microsoft-entra-id-application"
                )}
                isExternalLink
                hasUnderline
                newTabLabel={t("chat_opens_in_new_tab")}
                className="inline-flex min-h-6 items-center self-start text-sm pointer-coarse:min-h-11"
              >
                {t("sharepoint_setup_guide_link")}
              </Link>
            </>
          ) : null}
        </DialogHeader>

        {demo ? (
          <DemoScenarioPicker
            value={demo.scenario}
            scenarios={setupScenarios}
            onChange={demo.setScenario}
          />
        ) : (
          <RefreshError queries={[configQuery]} />
        )}
        {loadFailed ? (
          <ListError
            error={configQuery.error}
            title={t("sharepoint_app_load_failed")}
            isRetrying={configQuery.isFetching}
            onRetry={() => void configQuery.refetch()}
          />
        ) : isPending ? (
          <LoadingState rows={1} height={160} label={t("loading_configuration")} />
        ) : config ? (
          <div className="flex flex-col gap-4">
            <CurrentConfiguration
              config={config}
              onConflict={() => changeOpen(false)}
              simulate={demo ? testDemoConnection : undefined}
            />
            {demo && !updatingSecret && (
              <div>
                <Button label={t("sharepoint_demo_open_source")} href={demo.sourceHref} />
              </div>
            )}
            {updatingSecret ? (
              <ConfirmedSecretInput
                label={t("new_client_secret")}
                confirmLabel={t("confirm_client_secret")}
                description={t("client_secret_description")}
                value={clientSecret}
                confirmation={clientSecretConfirmation}
                onValueChange={setClientSecret}
                onConfirmationChange={setClientSecretConfirmation}
                mismatchMessage={t("secret_values_do_not_match")}
                autoComplete="off"
                isRequired
                requiredMessage={t("required_field")}
                valueError={submitted && secretBlank ? t("required_field") : undefined}
                showErrors={submitted}
                valueRef={secretRef}
                confirmationRef={secretConfirmationRef}
              />
            ) : (
              <CautionNote>{t("sharepoint_change_auth_warning")}</CautionNote>
            )}
          </div>
        ) : (
          <div className="flex flex-col gap-5">
            <RadioList
              label={t("choose_auth_method")}
              description={t("sharepoint_auth_method_permanent")}
              value={authMethod}
              onChange={(value) => {
                setAuthMethod(value as AuthMethod);
                forgetDraftTest();
              }}
            >
              <RadioListItem
                value="service_account"
                align="start"
                label={
                  <span className="inline-flex flex-wrap items-center gap-2">
                    {t("service_account_option")}
                    <Badge variant="info" label={t("sharepoint_method_recommended")} />
                  </span>
                }
                description={t("service_account_description")}
              />
              <RadioListItem
                value="tenant_app"
                align="start"
                label={t("tenant_app_option")}
                description={t("tenant_app_description")}
              />
            </RadioList>
            <TextInput
              ref={clientIdRef}
              label={t("client_id")}
              description={t("client_id_description")}
              placeholder={t("admin_integrations_sharepoint_client_id_placeholder")}
              value={clientId}
              onChange={(value) => {
                setClientId(value);
                forgetDraftTest();
              }}
              isRequired
              autoComplete="off"
              {...KEYBOARD.identifier}
              status={
                shown(clientIdProblem) ? { type: "error", message: t("required_field") } : undefined
              }
            />
            <ConfirmedSecretInput
              label={t("client_secret")}
              confirmLabel={t("confirm_client_secret")}
              description={t("client_secret_description")}
              value={clientSecret}
              confirmation={clientSecretConfirmation}
              onValueChange={(value) => {
                setClientSecret(value);
                forgetDraftTest();
              }}
              onConfirmationChange={(value) => {
                setClientSecretConfirmation(value);
                forgetDraftTest();
              }}
              mismatchMessage={t("secret_values_do_not_match")}
              autoComplete="off"
              isRequired
              requiredMessage={t("required_field")}
              valueError={submitted && secretBlank ? t("required_field") : undefined}
              showErrors={submitted}
              valueRef={secretRef}
              confirmationRef={secretConfirmationRef}
            />
            <TextInput
              ref={tenantDomainRef}
              label={t("tenant_id_or_domain")}
              description={t("tenant_id_or_domain_description")}
              placeholder={t("sharepoint_tenant_domain_placeholder")}
              value={tenantDomain}
              onChange={(value) => {
                setTenantDomain(value);
                forgetDraftTest();
              }}
              isRequired
              autoComplete="off"
              {...KEYBOARD.identifier}
              status={
                shown(tenantDomainProblem)
                  ? { type: "error", message: t("required_field") }
                  : undefined
              }
            />
            {testResult ? (
              <ConnectionTestResult result={testResult} successTitle={t("connection_successful")} />
            ) : null}
          </div>
        )}

        <DialogFooter className="flex-wrap gap-2">
          {/* Nothing to cancel while the saved configuration is only shown. */}
          <Button
            label={t(config && !updatingSecret ? "close" : "cancel")}
            onClick={() => changeOpen(false)}
          />
          {!loaded ? null : config ? (
            updatingSecret ? (
              <>
                <Button label={t("back")} onClick={stopUpdatingSecret} />
                <Button
                  label={t(demo ? "sharepoint_fixture_simulate_save" : "save")}
                  variant="primary"
                  isLoading={save.isPending}
                  isInterruptible
                  onClick={saveCredentials}
                />
              </>
            ) : (
              <>
                <Button
                  ref={updateSecretRef}
                  label={t("update_secret")}
                  onClick={startUpdatingSecret}
                />
                <Button
                  label={t("delete_sharepoint_app")}
                  variant="destructive"
                  onClick={() => onRequestDelete(config.configuration_revision)}
                />
              </>
            )
          ) : authMethod === "tenant_app" ? (
            <>
              <Button
                label={t("test_connection")}
                isLoading={draftTest.isPending}
                isInterruptible
                onClick={() => {
                  if (!checkFields()) return;
                  if (demo) setTestResult(testDemoConnection());
                  else if (!draftTest.isPending) draftTest.mutate(draftRun.current);
                }}
              />
              <Button
                label={t(demo ? "sharepoint_fixture_simulate_save" : "save")}
                variant="primary"
                isLoading={save.isPending}
                isInterruptible
                onClick={saveCredentials}
              />
            </>
          ) : (
            <Button
              label={t(
                demo
                  ? "sharepoint_fixture_simulate_sign_in"
                  : signingIn
                    ? "redirecting"
                    : "sign_in_with_microsoft"
              )}
              variant="primary"
              isLoading={signingIn}
              isInterruptible
              onClick={saveCredentials}
            />
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
