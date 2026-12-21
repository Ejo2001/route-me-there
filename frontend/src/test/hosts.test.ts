import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import ts from "typescript";
import { describe, expect, it } from "vitest";
import { bareHost, hostPort, urlHost } from "@/lib/hosts";

describe("hosts", () => {
  it("brackets an IPv6 literal exactly once, whichever form it comes in", () => {
    expect(urlHost("[::1]")).toBe("[::1]"); // location.hostname
    expect(urlHost("::1")).toBe("[::1]"); // a bind address
    expect(urlHost("fd00::10")).toBe("[fd00::10]");
    expect(urlHost("192.168.1.10")).toBe("192.168.1.10");
    expect(urlHost("rmt.local")).toBe("rmt.local");
    expect(bareHost("[fd00::10]")).toBe("fd00::10");
    expect(bareHost("fd00::10")).toBe("fd00::10");
    expect(bareHost("rmt.local")).toBe("rmt.local");
    expect(hostPort("[::]", 11434)).toBe("[::]:11434");
    expect(hostPort("::", 11434)).toBe("[::]:11434");
    expect(hostPort("10.0.0.2", "11500")).toBe("10.0.0.2:11500");
    expect(hostPort("rmt.lan", 65535)).toBe("rmt.lan:65535");
  });
});

// A host joined to a port by hand gets an IPv6 literal wrong one way or the other: `location.hostname` already
// brackets it ("[::1]", so "[${host}]" doubles them) and a bind address does not ("::", so "${host}:" is ambiguous).
// Every join goes through hostPort (lib/hosts.ts): this fails on `${host}:${port}` in a template or {host}:{port} in JSX.
const SRC = path.resolve(__dirname, "..");
const FILES = (readdirSync(SRC, { recursive: true }) as string[])
  .filter((f) => /\.tsx?$/.test(f) && !f.startsWith("test/") && f !== path.join("lib", "hosts.ts"))
  .sort();
const PORT = /port/i;

/** Every hand-made host:port join of one file, as "file:line". */
function joins(file: string, text = readFileSync(path.join(SRC, file), "utf8")): string[] {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, file.endsWith(".tsx") ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const found: string[] = [];
  const report = (node: ts.Node, host: ts.Node, port: ts.Node) => {
    if (PORT.test(port.getText()) && !PORT.test(host.getText())) found.push(`${file}:${source.getLineAndCharacterOfPosition(node.getStart()).line + 1}`);
  };
  const visit = (node: ts.Node) => {
    if (ts.isTemplateExpression(node)) {
      node.templateSpans.forEach((span, i) => {
        const next = node.templateSpans[i + 1];
        if (next && span.literal.text === ":") report(node, span.expression, next.expression);
      });
    }
    if (ts.isJsxElement(node)) {
      const children = node.children;
      children.forEach((child, i) => {
        const [text, after] = [children[i + 1], children[i + 2]];
        if (ts.isJsxExpression(child) && child.expression && text && ts.isJsxText(text) && text.text === ":" && after && ts.isJsxExpression(after) && after.expression) {
          report(child, child.expression, after.expression);
        }
      });
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

describe("host:port joins", () => {
  it("finds the source files, and what the check is for", () => {
    expect(FILES).toContain(path.join("lib", "api.ts"));
    expect(FILES).not.toContain(path.join("lib", "hosts.ts"));
    expect(joins("t.ts", "const u = `http://${host}:${settings.api_port}/v1`;")).toEqual(["t.ts:1"]);
    expect(joins("j.tsx", "const A = () => <code>{address}:{s.port}</code>;")).toEqual(["j.tsx:1"]);
    // through the helper, and a port mapping, are fine
    expect(joins("ok.tsx", 'const u = `http://${hostPort(host, port)}/v1`; const d = `ports: "${port}:${port}"`; const A = () => <code>{hostPort(a, port)}</code>;')).toEqual([]);
  });

  it.each(FILES)("%s: joins a host and a port only through hostPort", (file) => {
    expect(joins(file)).toEqual([]);
  });
});
