export const FORM_FIELDS = "input, textarea, select, form, [contenteditable]";

export function stripFormFields(root) {
  for (const element of [...root.querySelectorAll(FORM_FIELDS)]) {
    element.remove();
  }
  return root;
}
