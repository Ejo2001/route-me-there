import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import ts from "typescript";
import { describe, expect, it } from "vitest";

// Whether a click submits a form is the clicked button's type at the time of the click's default action, which runs
// after React has re-rendered. When a conditional swaps one button for another in the same place, React keeps the DOM
// node and only changes its attributes: a type="button" that re-renders as type="submit" during its own click
// submits the form (the backend dialog's old Next did, and created the server). jsdom's act()-wrapped events cannot
// show this, so the sources are checked instead.
const SRC = path.resolve(__dirname, "..");
const FILES = (readdirSync(SRC, { recursive: true }) as string[]).filter((f) => f.endsWith(".tsx") && !f.startsWith("test/")).sort();
const BUTTONS = new Set(["button", "Button", "motion.button"]);
const FORMS = new Set(["form", "motion.form"]);

type Element = ts.JsxElement | ts.JsxSelfClosingElement;
const isElement = (n: ts.Node): n is Element => ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n);
const opening = (n: Element) => (ts.isJsxElement(n) ? n.openingElement : n);
const tagOf = (n: Element) => opening(n).tagName.getText();
function attribute(n: Element, name: string): string | undefined {
  for (const attr of opening(n).attributes.properties) {
    if (ts.isJsxAttribute(attr) && attr.name.getText() === name) return attr.initializer && ts.isStringLiteral(attr.initializer) ? attr.initializer.text : (attr.initializer?.getText() ?? "");
  }
  return undefined;
}
/** JSX children React renders in a place of their own (whitespace-only text between lines is dropped). */
const childrenOf = (n: ts.JsxElement | ts.JsxFragment) => n.children.filter((c) => !(ts.isJsxText(c) && c.containsOnlyTriviaWhiteSpaces));
function unwrap(n: ts.Node): ts.Node {
  while (ts.isParenthesizedExpression(n) || (ts.isJsxExpression(n) && n.expression)) n = ts.isParenthesizedExpression(n) ? n.expression : n.expression!;
  return n;
}

/** The buttons two JSX trees put in the same place with a different type: React keeps that node and flips its type. */
function flips(a: ts.Node, b: ts.Node): Element[] {
  [a, b] = [unwrap(a), unwrap(b)];
  if (ts.isJsxFragment(a) && ts.isJsxFragment(b)) return flipsAmong(childrenOf(a), childrenOf(b));
  if (!isElement(a) || !isElement(b) || tagOf(a) !== tagOf(b) || attribute(a, "key") !== attribute(b, "key")) return []; // a new node
  if (BUTTONS.has(tagOf(a))) return (attribute(a, "type") ?? "submit") !== (attribute(b, "type") ?? "submit") ? [a] : [];
  return ts.isJsxElement(a) && ts.isJsxElement(b) ? flipsAmong(childrenOf(a), childrenOf(b)) : [];
}
const flipsAmong = (a: ts.Node[], b: ts.Node[]) => a.flatMap((child, i) => (i < b.length ? flips(child, b[i]) : []));

/** Every problem of one file, as "file:line: what". */
function problems(file: string, text = readFileSync(path.join(SRC, file), "utf8")): string[] {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const at = (n: ts.Node) => `${file}:${source.getLineAndCharacterOfPosition(n.getStart()).line + 1}`;
  const found: string[] = [];
  const visit = (n: ts.Node, inForm: boolean) => {
    if (isElement(n) && FORMS.has(tagOf(n))) inForm = true;
    if (inForm && isElement(n) && BUTTONS.has(tagOf(n)) && attribute(n, "asChild") === undefined) {
      const type = attribute(n, "type");
      if (type !== "button" && type !== "submit") found.push(`${at(n)}: a ${tagOf(n)} in a form needs type="button" or type="submit" (${type === undefined ? "none makes it a submit button" : `not ${type}`})`);
    }
    // anywhere, not just inside a form here: the component may be rendered inside another file's form
    if (ts.isConditionalExpression(n)) for (const button of flips(n.whenTrue, n.whenFalse)) found.push(`${at(button)}: this ${tagOf(button)} changes its type in place when the condition at ${at(n)} flips (give the two buttons distinct keys, or keep one)`);
    ts.forEachChild(n, (child) => visit(child, inForm));
  };
  visit(source, false);
  return found;
}

describe("buttons and forms", () => {
  it("finds the source files, and what the check is for", () => {
    expect(FILES).toContain("components/BackendModal.tsx");
    // the old Next / Add backend pair, an untyped button in a form, and what is fine
    const flip = `const A = () => <form>{last ? <Button type="submit">Add</Button> : <Button type="button" onClick={next}>Next</Button>}</form>;`;
    expect(problems("flip.tsx", flip)).toEqual(['flip.tsx:1: this Button changes its type in place when the condition at flip.tsx:1 flips (give the two buttons distinct keys, or keep one)']);
    const nested = `const A = () => (cond ? <div><b /><button type="button" /></div> : <div><b /><button /></div>);`;
    expect(problems("nested.tsx", nested)).toHaveLength(1);
    expect(problems("untyped.tsx", `const A = () => <form><Button onClick={go}>Go</Button></form>;`)).toEqual(['untyped.tsx:1: a Button in a form needs type="button" or type="submit" (none makes it a submit button)']);
    const fine = `const A = () => <form>{last ? <Button key="add" type="submit" /> : <Button key="next" type="button" />}{x ? <Button type="button" /> : <Badge />}<Button asChild><a /></Button></form>;`;
    expect(problems("fine.tsx", fine)).toEqual([]);
  });

  it.each(FILES)("%s: no button can submit a form by accident", (file) => {
    expect(problems(file)).toEqual([]);
  });
});
