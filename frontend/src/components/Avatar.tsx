import { ImagePlus, Loader2, Trash2 } from "lucide-react";
import { useRef, useState, type ChangeEvent, type ReactNode } from "react";
import { FieldHint } from "@/components/FormHints";
import { Button } from "@/components/ui/button";
import { ApiError, AVATAR_TYPES, avatarFileProblem, avatarSrc } from "@/lib/api";
import { cn } from "@/lib/utils";

/**
 * A user's or server's picture. Only server-generated `/api/avatars/…` paths are ever used as the image source
 * (`avatarSrc`); without one, or when the file no longer loads, `fallback` is shown instead. Every URL gets its own
 * `<img>` (keyed by it), so a late error from the previous picture (deleted when it was replaced) never hides the new one.
 */
export function Avatar({ url, label, fallback, className }: { url?: string | null; label: string; fallback: ReactNode; className?: string }) {
  const src = avatarSrc(url);
  const [failed, setFailed] = useState<string | null>(null);
  if (!src || failed === src) return <>{fallback}</>;
  return <img key={src} src={src} alt={label} draggable={false} onError={() => setFailed(src)} className={cn("shrink-0 select-none rounded-full object-cover", className)} />;
}

/**
 * Preview + "Upload image" / "Remove" for an avatar. The file is checked here first (type, size) and uploaded at once
 * through `onUpload`; errors from the server are shown under the buttons.
 */
export function AvatarUpload({ id, url, label, fallback, className, onUpload, onRemove }: { id: string; url?: string | null; label: string; fallback: ReactNode; className?: string; onUpload: (file: File) => Promise<void>; onRemove: () => Promise<void> }) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<"upload" | "remove" | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const hasImage = Boolean(avatarSrc(url));

  const run = async (kind: "upload" | "remove", action: () => Promise<void>) => {
    setBusy(kind);
    setProblem(null);
    try {
      await action();
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : "Could not save the image");
    } finally {
      setBusy(null);
    }
  };

  const pick = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = ""; // picking the same file again still fires a change
    if (!file) return;
    const issue = avatarFileProblem(file);
    if (issue) {
      setProblem(issue);
      return;
    }
    void run("upload", () => onUpload(file));
  };

  return (
    <div className="flex items-center gap-3" data-testid={`${id}-avatar`}>
      <Avatar url={url} label={label} fallback={fallback} className={cn("h-12 w-12", className)} />
      <div className="grid min-w-0 gap-1">
        <input ref={input} id={id} type="file" accept={AVATAR_TYPES.join(",")} className="sr-only" tabIndex={-1} aria-label={`Upload ${label}`} onChange={pick} />
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" size="sm" disabled={busy !== null} onClick={() => input.current?.click()}>
            {busy === "upload" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ImagePlus className="h-3.5 w-3.5" />}
            {hasImage ? "Change image" : "Upload image"}
          </Button>
          {hasImage && (
            <Button type="button" variant="ghost" size="sm" disabled={busy !== null} onClick={() => void run("remove", onRemove)} aria-label={`Remove ${label}`}>
              {busy === "remove" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
              Remove
            </Button>
          )}
        </div>
        <p className="text-xs text-muted-foreground">PNG, JPEG, WebP or GIF, up to 2 MB. Stored on this server only.</p>
        <FieldHint message={problem} />
      </div>
    </div>
  );
}
