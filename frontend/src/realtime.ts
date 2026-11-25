import { createContext, useContext, type Dispatch } from "react";
import { initialRealtimeState, type RealtimeAction, type RealtimeState } from "@/lib/events";

export interface RealtimeHandle extends RealtimeState {
  /** Feed server-side counters / snapshots into the reducer (e.g. seed totals from /api/admin/stats). */
  dispatch: Dispatch<RealtimeAction>;
}

export const RealtimeContext = createContext<RealtimeHandle>({ ...initialRealtimeState, dispatch: () => undefined });

export function useRealtime(): RealtimeHandle {
  return useContext(RealtimeContext);
}
