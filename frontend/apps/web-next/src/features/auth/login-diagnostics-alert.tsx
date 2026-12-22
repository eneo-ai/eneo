import { useState } from "react";
import { Copy } from "lucide-react";
import { useTranslations } from "use-intl";
import { Button } from "@astryxdesign/core/Button";
import { Banner } from "@astryxdesign/core/Banner";
import { SuccessMark } from "@/components/composites/success-mark";
import { loginDiagnosticMessageKey, type LoginDiagnostics } from "@/lib/auth/login-diagnostics";
import { useCopy } from "@/lib/hooks/use-copy";

/** The reference support asks for after a failed sign-in, with a button that copies it. */
export function CorrelationReference({ id }: { id: string }) {
  const t = useTranslations();
  const { copy } = useCopy();
  const [copies, setCopies] = useState(0);
  return (
    <div className="grid min-w-0 items-center gap-x-2 gap-y-1 @min-[16rem]:grid-cols-[1fr_auto]">
      <span className="text-ax-text-secondary text-xs font-medium">
        {t("oidc_correlation_hint")}
      </span>
      <code className="text-ax-text font-mono text-sm break-all select-all @min-[16rem]:col-span-2 @min-[16rem]:row-start-2">
        {id}
      </code>
      <Button
        type="button"
        size="sm"
        variant="ghost"
        width="8rem"
        className="justify-self-start @min-[16rem]:col-start-2 @min-[16rem]:row-start-1"
        label={t(copies ? "copied" : "copy")}
        aria-label={copies ? undefined : t("copy_correlation_id")}
        icon={
          copies ? (
            <SuccessMark replayKey={copies} />
          ) : (
            <Copy className="size-4" aria-hidden="true" />
          )
        }
        onClick={async () => {
          const copied = await copy(id);
          setCopies((previous) => (copied ? previous + 1 : 0));
        }}
      />
    </div>
  );
}

export function LoginErrorBanner({
  title,
  description,
  referenceId,
  detail,
  info
}: {
  title: string;
  description?: string;
  referenceId?: string;
  detail?: string;
  info?: string;
}) {
  return (
    <Banner
      status="error"
      title={<span className="text-ax-text text-base leading-tight font-semibold">{title}</span>}
      description={
        description && <span className="text-ax-text-secondary text-sm">{description}</span>
      }
      collapsible={false}
    >
      {detail || info || referenceId ? (
        <div className="@container flex min-w-0 flex-col gap-3 text-xs [overflow-wrap:anywhere]">
          {detail && <p>{detail}</p>}
          {info && <code>{info}</code>}
          {referenceId && <CorrelationReference key={referenceId} id={referenceId} />}
        </div>
      ) : null}
    </Banner>
  );
}

export function LoginDiagnosticsAlert({ diagnostics }: { diagnostics: LoginDiagnostics }) {
  const t = useTranslations();
  return (
    <LoginErrorBanner
      title={t("authentication_failed")}
      description={t(loginDiagnosticMessageKey(diagnostics))}
      detail={diagnostics.rawDetail && t("oidc_error_detail", { detail: diagnostics.rawDetail })}
      info={diagnostics.info}
      referenceId={diagnostics.correlation}
    />
  );
}
