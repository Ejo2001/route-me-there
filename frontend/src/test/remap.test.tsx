import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ModelRemap } from "@/components/ModelRemap";
import type { Route } from "@/lib/api";
import { remapsFor } from "@/pages/Backends";

describe("remapped model display", () => {
  it("spells out requested ➔ upstream (server) and shows a plain name when nothing was remapped", () => {
    const { rerender } = render(<ModelRemap requested="bonsai-2:27b" upstream="gemma4:e4b" server="gpu-node-1" />);
    expect(screen.getByTestId("model-remap")).toHaveTextContent("bonsai-2:27b (requested) ➔ gemma4:e4b (gpu-node-1)");
    rerender(<ModelRemap requested="bonsai-2:27b" upstream="gemma4:e4b" />);
    expect(screen.getByTestId("model-remap")).toHaveTextContent("bonsai-2:27b (requested) ➔ gemma4:e4b");
    rerender(<ModelRemap requested="gemma4:e4b" upstream="gemma4:e4b" server="gpu-node-1" />);
    expect(screen.queryByTestId("model-remap")).toBeNull();
    expect(screen.getByText("gemma4:e4b")).toBeInTheDocument();
  });

  it("lists the rules that remap a model onto a server (primary, fallback and race targets)", () => {
    const route = (over: Partial<Route>): Route => ({ id: 1, public_model_name: "bonsai-2:27b", routing_mode: "PRIMARY_FALLBACK", primary_backend_id: null, primary_upstream_model: null, fallback_backend_id: null, fallback_upstream_model: null, race_targets: [], ...over }) as Route;
    const routes = [
      route({ primary_backend_id: 1, primary_upstream_model: "gemma4:e4b", fallback_backend_id: 2, fallback_upstream_model: "small" }),
      route({ public_model_name: "same", primary_backend_id: 1, primary_upstream_model: "same" }),
      route({ public_model_name: "racer", routing_mode: "RACE_FASTEST", race_targets: [{ backend_id: 1, upstream_model_name: "gemma4:e4b" }] as Route["race_targets"] }),
      route({ public_model_name: "*", primary_backend_id: 1, primary_upstream_model: "*" }),
    ];
    expect(remapsFor(routes, 1)).toEqual([{ requested: "bonsai-2:27b", upstream: "gemma4:e4b" }, { requested: "racer", upstream: "gemma4:e4b" }]);
    expect(remapsFor(routes, 2)).toEqual([{ requested: "bonsai-2:27b", upstream: "small" }]);
    expect(remapsFor(routes, 3)).toEqual([]);
  });
});
