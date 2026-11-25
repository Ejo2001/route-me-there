import { describe, expect, it } from "vitest";
import { aclModelOptions, modelCatalogue, pruneAllowedModels, routeBackendIds } from "@/lib/acl";
import type { Backend, Route } from "@/lib/api";

const server = (id: number, name: string, models: string[], enabled = true) => ({ id, name, discovered_models: models, is_enabled: enabled }) as unknown as Backend;
const rule = (name: string, primary: number | null, fallback: number | null = null, race: number[] = []) =>
  ({ public_model_name: name, primary_backend_id: primary, fallback_backend_id: fallback, race_targets: race.map((backend_id) => ({ backend_id })) }) as unknown as Route;

const backends = [server(1, "gpu-node-1", ["gemma4:e4b", "shared"]), server(2, "gpu-node-2", ["llama3:70b", "shared"]), server(3, "Off", ["hidden"], false)];
const routes = [rule("bonsai-2:27b", 1), rule("safe", 2, 1), rule("fastest", null, null, [2, 3]), rule("*", 1), rule("shared", 2)];

describe("ACL model options", () => {
  it("lists every discovered model and every rule name for all servers", () => {
    const options = aclModelOptions(["*"], backends, routes);
    expect(options.map((o) => o.value)).toEqual(["bonsai-2:27b", "fastest", "gemma4:e4b", "llama3:70b", "safe", "shared"]);
    expect(options.filter((o) => o.badge).map((o) => [o.value, o.badge])).toEqual([["bonsai-2:27b", "route"], ["fastest", "route"], ["safe", "route"], ["shared", "route"]]);
    expect(options.find((o) => o.value === "shared")?.hint).toBe("gpu-node-1, gpu-node-2");
  });

  it("shows only what the ticked servers host or what rules route to them", () => {
    const options = aclModelOptions(["1"], backends, routes);
    expect(options.map((o) => [o.value, o.hint, o.badge])).toEqual([
      ["bonsai-2:27b", undefined, "custom route ➔ gpu-node-1"], // primary
      ["gemma4:e4b", "gpu-node-1", undefined],
      ["safe", undefined, "custom route ➔ gpu-node-1"], // fallback target
      ["shared", "gpu-node-1", undefined],
    ]);
    expect(aclModelOptions(["2"], backends, routes).map((o) => o.value)).toEqual(["fastest", "llama3:70b", "safe", "shared"]); // race target
    expect(aclModelOptions([], backends, routes)).toEqual([]);
    expect(routeBackendIds(routes[2])).toEqual([2, 3]);
    expect(modelCatalogue(backends, routes).has("hidden")).toBe(false);
  });

  it("prunes unreachable models but keeps hand-typed names and leaves the list alone until a server is ticked", () => {
    const picked = ["gemma4:e4b", "llama3:70b", "bonsai-2:27b", "my-custom"];
    expect(pruneAllowedModels(picked, ["1"], backends, routes)).toEqual(["gemma4:e4b", "bonsai-2:27b", "my-custom"]);
    expect(pruneAllowedModels(picked, ["2"], backends, routes)).toEqual(["llama3:70b", "my-custom"]);
    expect(pruneAllowedModels(picked, [], backends, routes)).toEqual(picked);
    expect(pruneAllowedModels(picked, ["*"], backends, routes)).toEqual(picked);
    expect(pruneAllowedModels(["*"], ["1"], backends, routes)).toEqual(["*"]);
  });
});
