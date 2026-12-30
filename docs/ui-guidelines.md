# UI guidelines

Seven rules for every screen, in the core UI and in extension UIs. `ui/tests/forms.test.mjs` enforces the ones a test can see. Code carries no comments, so the reasons live here.

Primitives live in `ui/src/components/form/` and are imported from `@pheasant/ui/components/form`. That alias resolves in `ui/tsconfig.json` and `ui/vite.config.ts`, so extensions under `extensions/*/ui` import them the same way.

```tsx
import { Button, Field, FormActions, Select, TextInput } from "@pheasant/ui/components/form";
```

Primitives forward refs and spread native props, so they replace bare elements one for one, `data-*` attributes included.

## 1. Every form control is a primitive

No bare `<input>`, `<select>`, `<textarea>` or `<button>` outside `components/form/`. One implementation means one place to fix focus, sizing, labelling and pending behaviour, and the test can tell a missed control from a deliberate one.

| Bare element | Primitive |
| --- | --- |
| `<input type="text">`, `email`, `url`, `password`, `search` | `TextInput` |
| `<input type="number">` | `NumberInput` (`onValueChange` gives `number \| null`) |
| `<textarea>` | `TextArea` |
| `<select>` | `Select` (children are `<option>`s) |
| `<input type="checkbox">` | `Checkbox` (`label` renders the wrapping label) |
| a toggle button with `aria-pressed` | `Switch` (`checked`, `onCheckedChange`) |
| a row of mutually exclusive buttons | `SegmentedControl` |
| `<button>` | `Button` |
| `<fieldset>` | `Fieldset` |

Migrating a button with a handler keeps the handler and picks a variant:

```tsx
<button className="btn btn--primary" onClick={save}>Save</button>
<Button variant="primary" onClick={save}>Save</Button>
```

`variant` is `primary`, `secondary` (the default), `ghost`, `danger` or `icon`. `plain` keeps a button's own look (a tab, a chip, a list row, a link-like control): it adds no `.btn` classes, only `form-control`, which holds the 24px (44px on touch) target, so the element's own `className` styles it as before. `TextInput`, `Select` and `TextArea` take a `plain` prop for the same reason: a control that was not a `.text-input` before (the chat composer, an inline filter) keeps its own look and gains only `form-control`. `size="small"` replaces `btn--small`. `Button` defaults to `type="button"`; pass `type="submit"` inside a `<form>`.

`forms.test.mjs` keeps an `ALLOWLIST` of files that still hold bare elements, with a count each. A count may only fall: migrating a file means lowering or deleting its entry, and the test fails when an entry is stale. The sweep is done when the list is empty.

## 2. Every control has a visible or `aria` label, tied by `Field`

A placeholder is not a label, and a screen reader needs the control and its text joined. `Field` generates the `id`, renders the `<label>`, and gives the control `aria-describedby` and `aria-invalid` through context, so the control child needs no wiring.

```tsx
<Field label="Source name" hint="Used in citations." error={create.error && serviceErrorMessage(create.error)} required>
  <TextInput value={name} onChange={(event) => setName(event.target.value)} />
</Field>
```

- `hideLabel` keeps the label for assistive technology and hides it visually, for a search box.
- `group` renders the label as a `span`, for `SegmentedControl` and other non-labelable controls; the control then uses `aria-labelledby`.
- A `Checkbox` or `Switch` with a `label` prop labels itself and does not need a `Field`.
- An icon `Button` must carry `aria-label` or `aria-labelledby`; its props type refuses to compile without one.

```tsx
<Button variant="icon" aria-label="Close panel" onClick={close}>×</Button>
```

## 3. Text is never under 12px, and targets are large enough

Text is at least 12px after the user's text-size scale (`--fs`), written `max(12px, calc(13.5px * var(--fs)))`. Targets are at least 24px, and 44px under `(pointer: coarse)`. This is the answer-chrome rule, applied to every control. Inputs go to 16px on touch because iOS zooms a page when a smaller field takes focus.

## 4. Controls only use design tokens

Colours, radii and spacing come from `ui/src/styles.css` (`var(--text)`, `var(--radius-md)`, `calc(8px * var(--sp))`). A raw hex colour, an `rgb()` call, a pixel radius or a bare pixel font size in `form.css` fails the test, because a raw value does not follow the theme, dark mode or the text-size setting.

## 5. Mutations show `pending`, block re-submit and show the refusal

The service layer refuses with a specific message and a stable code. A generic "failed" throws that away. `Button` takes `pending`, which shows a spinner, sets `aria-busy` and disables the button, so a second click cannot submit twice. `serviceErrorMessage(error)` returns the refusal text of an `ApiError` (or any `Error`), and `mutationState(mutation)` gives both at once for a react-query mutation.

```tsx
const create = useMutation({ mutationFn: () => api.createSource(draft) });
const { pending, error } = mutationState(create);

<Field label="Name" error={error}>
  <TextInput value={name} onChange={(event) => setName(event.target.value)} />
</Field>
<FormActions>
  <Button variant="primary" pending={pending} onClick={() => create.mutate()}>Add source</Button>
</FormActions>
```

An error that belongs to no single field goes in a `role="alert"` message beside `FormActions`.

## 6. Permission-gated controls use `data-permission`

A control the caller may not use carries `data-permission="<permission>"` and is hidden or disabled exactly as the server says, never by a client-side guess. The primitives pass the attribute through to the element.

```tsx
<Button data-permission="sources.manage" variant="danger" onClick={remove}>Remove</Button>
```

## 7. A page tells the agent what is open

The **Agent** button on every page works on what is open. A row gets `<PickItem kind id name />` and
`{...itemMark(kind, id)}` (it shows what a step changed), and a page with one thing open calls
`useOpenItem(kind, id, name)`, all from `ui/src/agent/`. Send ids only, never contents. The kind must
exist in `services/page_tabs.py` or in the extension's `page_tabs`.

## 8. Phones: one column, full-width controls

Below 860px forms are one column and controls are full width. `form.css` does this for `Field`, `Fieldset`, text controls, `SegmentedControl` and `FormActions` (buttons stack). Do not set fixed widths on a control; let the layout decide.

## Running the enforcing test

```bash
cd ui
node --test tests/forms.test.mjs
npm test
```

The test scans `ui/src` and `extensions/*/ui` (`.tsx`, by parsing JSX, so strings and text are not miscounted), checks that every primitive is exported from the barrel, that `form.css` uses tokens, size floors and the phone layout, and that the primitives carry no comments.
