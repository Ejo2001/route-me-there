import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import ts from "typescript";
import { describe, expect, it } from "vitest";

// jsdom has no layout, so these classes of horizontal-scroll and clipping bugs are checked in the sources.
const SRC = path.resolve(__dirname, "..");
const PAGES = readdirSync(path.join(SRC, "pages")).filter((f) => f.endsWith(".tsx")).sort();

const classTokens = (className: string) => className.split(/\s+/).filter(Boolean);
function classNameOf(element: ts.JsxElement | ts.JsxSelfClosingElement): string | undefined {
  const opening = ts.isJsxElement(element) ? element.openingElement : element;
  for (const attr of opening.attributes.properties) {
    if (ts.isJsxAttribute(attr) && attr.name.getText() === "className" && attr.initializer && ts.isStringLiteral(attr.initializer)) return attr.initializer.text;
  }
  return undefined;
}
function unwrap(n: ts.Node): ts.Node {
  while (ts.isParenthesizedExpression(n)) n = n.expression;
  return n;
}

/** The elements the default-exported page component returns (its own `return`s, not those of nested functions). */
function pageRoots(file: string): Array<{ line: number; className: string | undefined }> {
  const source = ts.createSourceFile(file, readFileSync(path.join(SRC, "pages", file), "utf8"), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const page = source.statements.find((s): s is ts.FunctionDeclaration => ts.isFunctionDeclaration(s) && Boolean(s.modifiers?.some((m) => m.kind === ts.SyntaxKind.DefaultKeyword)));
  if (!page?.body) return [];
  const roots: Array<{ line: number; className: string | undefined }> = [];
  const visit = (n: ts.Node) => {
    if (ts.isFunctionLike(n)) return;
    if (ts.isReturnStatement(n) && n.expression) {
      const value = unwrap(n.expression);
      if (ts.isJsxElement(value) || ts.isJsxSelfClosingElement(value)) roots.push({ line: source.getLineAndCharacterOfPosition(value.getStart()).line + 1, className: classNameOf(value) });
    }
    ts.forEachChild(n, visit);
  };
  ts.forEachChild(page.body, visit);
  return roots;
}

describe("layout guards", () => {
  it("every page's root grid sets its columns (an implicit auto column grows to the widest table: horizontal page scroll)", () => {
    const problems: string[] = [];
    let grids = 0;
    for (const file of PAGES) {
      for (const root of pageRoots(file)) {
        const tokens = classTokens(root.className ?? "");
        if (!tokens.includes("grid")) continue;
        grids += 1;
        if (!tokens.some((t) => t.startsWith("grid-cols-"))) problems.push(`pages/${file}:${root.line}: add grid-cols-1 (minmax(0, 1fr)) to the root grid`);
      }
    }
    expect(grids).toBeGreaterThanOrEqual(6); // Dashboard, Backends, Model Routes, API Keys & Logs, Users, Settings
    expect(problems).toEqual([]);
  });

  it("dialogs never grow past the window: the base caps the height and scrolls, and no dialog takes that away", () => {
    const base = readFileSync(path.join(SRC, "components/ui/dialog.tsx"), "utf8");
    expect(base).toMatch(/max-h-\[calc\(100vh-2rem\)\]/);
    expect(base).toMatch(/\boverflow-y-auto\b/);
    const problems: string[] = [];
    const files = (readdirSync(SRC, { recursive: true }) as string[]).filter((f) => f.endsWith(".tsx") && !f.startsWith("test/"));
    for (const file of files) {
      const text = readFileSync(path.join(SRC, file), "utf8");
      if (!text.includes("<DialogContent")) continue; // parsing every file took seconds with all test files in parallel
      const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
      const visit = (n: ts.Node) => {
        if ((ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n)) && (ts.isJsxElement(n) ? n.openingElement : n).tagName.getText() === "DialogContent") {
          const bad = classTokens(classNameOf(n) ?? "").filter((t) => /^(overflow-(hidden|visible|clip)|overflow-y-(hidden|visible|clip)|max-h-none)$/.test(t));
          if (bad.length) problems.push(`${file}:${source.getLineAndCharacterOfPosition(n.getStart()).line + 1}: ${bad.join(" ")} stops the dialog from scrolling`);
        }
        ts.forEachChild(n, visit);
      };
      visit(source);
    }
    expect(problems).toEqual([]);
  });
});
