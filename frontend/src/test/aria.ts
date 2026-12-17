/** Every `aria-controls` in the document that names an element that is not there (a disclosure pointing at a panel it
 * only renders while open, a tab at a panel that is not mounted), as "element → #id". */
export function danglingAriaControls(): string[] {
  return [...document.querySelectorAll("[aria-controls]")].flatMap((el) =>
    (el.getAttribute("aria-controls") ?? "")
      .split(/\s+/)
      .filter((id) => id && !document.getElementById(id))
      .map((id) => `${el.tagName.toLowerCase()} "${el.getAttribute("aria-label") ?? el.textContent?.trim()}" → #${id}`),
  );
}
