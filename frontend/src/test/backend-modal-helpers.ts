import { fireEvent, screen } from "@testing-library/react";

/** Show the "Capabilities & models" tab of the backend dialog (a marker for problems may follow the name). */
export function showCapabilities(): void {
  fireEvent.click(screen.getByRole("tab", { name: /^Capabilities & models/ }));
}

/** Back to the "Connection" tab. */
export function showConnection(): void {
  fireEvent.click(screen.getByRole("tab", { name: /^Connection/ }));
}

/** Give a new server a name and an address it can be asked at (the Connection tab must be showing). */
export function fillConnection(name = "server", url = "http://server.lan:8080"): void {
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: name } });
  fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: url } });
}
