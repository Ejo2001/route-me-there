import { AlertCircle, AlertTriangle } from "lucide-react";
import { cn } from "@/lib/utils";

/** Why a form cannot be submitted yet: one entry per invalid field. */
export interface FormProblem {
  field: string;
  message: string;
}

export const problemFor = (problems: FormProblem[], field: string): string | undefined => problems.find((p) => p.field === field)?.message;

/** "Password must be at least 8 characters (currently 4/8)" */
export function minLengthProblem(label: string, value: string, min: number): string | null {
  return value.length < min ? `${label} must be at least ${min} characters (currently ${value.length}/${min})` : null;
}

/** Validation reason shown right below an input. */
export function FieldHint({ id, message, className }: { id?: string; message?: string | null; className?: string }) {
  if (!message) return null;
  return (
    <p id={id} role="alert" className={cn("flex items-start gap-1 text-xs text-amber-600 dark:text-amber-400", className)}>
      <AlertCircle className="mt-0.5 h-3 w-3 shrink-0" />
      <span>{message}</span>
    </p>
  );
}

/** Next to the submit button: every reason the button is disabled, so it is never silently greyed out. */
export function SubmitBlockers({ problems, className }: { problems: FormProblem[]; className?: string }) {
  if (!problems.length) return null;
  return (
    <ul data-testid="submit-blockers" aria-label="Why this cannot be saved yet" className={cn("grid gap-0.5 text-xs text-amber-600 dark:text-amber-400", className)}>
      {problems.map((p) => (
        <li key={p.field} className="flex items-start gap-1">
          <AlertCircle className="mt-0.5 h-3 w-3 shrink-0" />
          <span>{p.message}</span>
        </li>
      ))}
    </ul>
  );
}

/** Numbered, titled block of a modal form. */
export function FormSection({ step, title, description, children, className }: { step?: number; title: string; description?: string; children: React.ReactNode; className?: string }) {
  return (
    <section aria-label={title} className={cn("rounded-xl border border-border bg-background/40 p-4", className)}>
      <div className="mb-4 flex items-start gap-2.5">
        {step !== undefined && <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-emerald-500/15 font-mono text-xs font-semibold text-emerald-600 dark:text-emerald-400">{step}</span>}
        <div className="min-w-0">
          <h3 className="text-sm font-semibold leading-6">{title}</h3>
          {description && <p className="text-xs text-muted-foreground">{description}</p>}
        </div>
      </div>
      {children}
    </section>
  );
}

/** Inline amber warning next to a server / model picker: the model it would ask for is not on that server. */
export function ModelMissingHint({ server, model, className }: { server?: string; model: string; className?: string }) {
  return (
    <span
      role="status"
      data-testid="model-missing"
      title={`${server ?? "This server"} does not list "${model}": requests routed here would fail. Pick a model it hosts, or another server.`}
      className={cn("inline-flex shrink-0 items-center gap-1 rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-400", className)}
    >
      <AlertTriangle className="h-3 w-3" aria-hidden /> Model not on server
    </span>
  );
}
