/**
 * Things any part of the app can ask the shell to do. The dialogs and the
 * theme have one owner (`components/TopBar.tsx`), and the command bar, a
 * button deep in a page or an extension command ask it by name.
 */
export const SHELL_EVENTS = {
  openCommands: "pheasant:open-commands",
  openAgent: "pheasant:open-agent",
  openApiAuth: "pheasant:open-api-auth",
  toggleTheme: "pheasant:toggle-theme",
} as const;

export type ShellEvent = (typeof SHELL_EVENTS)[keyof typeof SHELL_EVENTS];

export function askShell(event: ShellEvent): void {
  window.dispatchEvent(new Event(event));
}

export function onShell(event: ShellEvent, listener: () => void): () => void {
  window.addEventListener(event, listener);
  return () => window.removeEventListener(event, listener);
}
