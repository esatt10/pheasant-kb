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
