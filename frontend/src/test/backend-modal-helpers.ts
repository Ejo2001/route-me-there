import { fireEvent, screen } from "@testing-library/react";

/**
 * Show step 2 "Capabilities & models" of the backend dialog: its tab for an existing server, Next for a new one
 * (step 1 needs a name and an address before it lets you on, so blank ones are filled in).
 */
export function showCapabilities(): void {
  const tab = screen.queryByRole("tab", { name: "Capabilities & models" });
  if (tab) {
    fireEvent.click(tab);
    return;
  }
  const name = screen.getByLabelText("Name") as HTMLInputElement;
  if (!name.value) fireEvent.change(name, { target: { value: "server" } });
  const url = screen.getByLabelText("Base URL") as HTMLInputElement;
  if (!url.value) fireEvent.change(url, { target: { value: "http://server.lan:8080" } });
  fireEvent.click(screen.getByRole("button", { name: /^Next/ }));
}

/** Back to step 1 "Connection". */
export function showConnection(): void {
  const tab = screen.queryByRole("tab", { name: "Connection" });
  fireEvent.click(tab ?? screen.getByRole("button", { name: /Back/ }));
}
