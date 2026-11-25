import { animate, motion, useMotionValue } from "framer-motion";
import type { LucideIcon } from "lucide-react";
import { useEffect, useState } from "react";
import { Card } from "@/components/ui/card";
import { cn } from "@/lib/utils";

export function AnimatedNumber({ value, format }: { value: number; format?: (v: number) => string }) {
  const mv = useMotionValue(value);
  const [display, setDisplay] = useState(value);
  useEffect(() => {
    const controls = animate(mv, value, { duration: 0.5, ease: "easeOut", onUpdate: (v) => setDisplay(v) });
    return () => controls.stop();
  }, [value, mv]);
  return <span>{format ? format(display) : Math.round(display).toLocaleString()}</span>;
}

export function KpiCard({
  label,
  value,
  format,
  hint,
  icon: Icon,
  accent = "cyan",
  textValue,
}: {
  label: string;
  value?: number;
  textValue?: string;
  format?: (v: number) => string;
  hint?: string;
  icon: LucideIcon;
  accent?: "cyan" | "emerald" | "amber" | "violet" | "orange" | "zinc";
}) {
  const ring = {
    cyan: "from-cyan-500/20 text-cyan-600 dark:text-cyan-500",
    emerald: "from-emerald-500/20 text-emerald-600 dark:text-emerald-500",
    amber: "from-amber-500/20 text-amber-600 dark:text-amber-500",
    violet: "from-violet-500/20 text-violet-600 dark:text-violet-500",
    orange: "from-orange-500/20 text-orange-600 dark:text-orange-500",
    zinc: "from-zinc-500/20 text-zinc-400",
  }[accent];
  return (
    <motion.div initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.25 }}>
      <Card className="relative overflow-hidden p-4">
        <div className={cn("pointer-events-none absolute -right-6 -top-6 h-24 w-24 rounded-full bg-gradient-to-br to-transparent blur-xl", ring)} />
        <div className="flex items-start justify-between">
          <div className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{label}</div>
          <Icon className={cn("h-4 w-4", ring.split(" ")[1])} />
        </div>
        <div className="mt-2 font-mono text-2xl font-semibold tabular-nums">
          {textValue !== undefined ? textValue : <AnimatedNumber value={value ?? 0} format={format} />}
        </div>
        {hint && <div className="mt-1 text-xs text-muted-foreground">{hint}</div>}
      </Card>
    </motion.div>
  );
}
