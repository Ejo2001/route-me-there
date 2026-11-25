import { ACL_ALL, type Backend, type Route } from "@/lib/api";

/** One pickable entry of an "Allowed models" list: a discovered model and / or a custom routing rule. */
export interface AclModelOption {
  value: string;
  label: string;
  /** Which server(s) host the model. */
  hint?: string;
  /** Small pill: "route" or "custom route ➔ <server>". */
  badge?: string;
}

export const NO_SERVERS_HINT = "Select one or more Allowed Servers on the left to see the models and custom routes they serve.";

/** Every server a rule can send traffic to: primary, fallback and race targets. */
export function routeBackendIds(route: Route): number[] {
  const ids = [route.primary_backend_id, route.fallback_backend_id, ...route.race_targets.map((t) => t.backend_id)];
  return [...new Set(ids.filter((id): id is number => id != null))];
}

const usable = (backends: Backend[]): Backend[] => backends.filter((b) => b.is_enabled !== false);
const namedRoutes = (routes: Route[]): Route[] => routes.filter((r) => r.public_model_name !== ACL_ALL);

/** Every model name RMT knows about; a selected name outside of it was typed into the custom input. */
export function modelCatalogue(backends: Backend[], routes: Route[], extraModels: string[] = []): Set<string> {
  const names = new Set<string>(extraModels);
  for (const b of usable(backends)) for (const m of b.discovered_models ?? []) names.add(m);
  for (const r of namedRoutes(routes)) names.add(r.public_model_name);
  return names;
}

/**
 * The models an "Allowed models" picker offers for the current "Allowed servers" selection.
 * All servers (`*`): every discovered model plus every routing-rule name (badged `route`).
 * Restricted: only models discovered on the ticked servers and rules whose primary, fallback or race target is
 * one of them (badged `custom route ➔ <server>`); nothing while no server is ticked.
 */
export function aclModelOptions(allowedBackends: string[], backends: Backend[], routes: Route[], extraModels: string[] = []): AclModelOption[] {
  const all = allowedBackends.includes(ACL_ALL);
  const allowed = new Set(allowedBackends);
  const servers = usable(backends).filter((b) => all || allowed.has(String(b.id)));
  const serverName = new Map(backends.map((b) => [b.id, b.name]));
  const options = new Map<string, AclModelOption>();
  const hosts = new Map<string, string[]>();
  for (const b of servers) for (const m of b.discovered_models ?? []) hosts.set(m, [...(hosts.get(m) ?? []), b.name]);
  for (const [model, names] of hosts) options.set(model, { value: model, label: model, hint: names.join(", ") });
  if (all) for (const model of extraModels) if (!options.has(model)) options.set(model, { value: model, label: model });
  for (const route of namedRoutes(routes)) {
    const targets = routeBackendIds(route).filter((id) => all || allowed.has(String(id)));
    if (!all && targets.length === 0) continue;
    const badge = all ? "route" : `custom route ➔ ${targets.map((id) => serverName.get(id) ?? `server ${id}`).join(", ")}`;
    const name = route.public_model_name;
    options.set(name, { ...(options.get(name) ?? { value: name, label: name }), badge });
  }
  return [...options.values()].sort((a, b) => a.label.localeCompare(b.label));
}

/**
 * Drop selected models that the new server selection can no longer reach. Names typed into the custom input
 * (unknown to the catalogue) are kept, and nothing is pruned while no server is ticked yet, so switching to
 * "Custom (restricted)" does not wipe the list before the first server is chosen.
 */
export function pruneAllowedModels(allowedModels: string[], allowedBackends: string[], backends: Backend[], routes: Route[], extraModels: string[] = []): string[] {
  if (allowedModels.includes(ACL_ALL) || allowedBackends.includes(ACL_ALL) || allowedBackends.length === 0) return allowedModels;
  const reachable = new Set(aclModelOptions(allowedBackends, backends, routes, extraModels).map((o) => o.value));
  const catalogue = modelCatalogue(backends, routes, extraModels);
  return allowedModels.filter((m) => reachable.has(m) || !catalogue.has(m));
}
