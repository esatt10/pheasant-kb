import assert from "node:assert/strict";
import { readdirSync, readFileSync, existsSync } from "node:fs";
import { join, relative, sep } from "node:path";
import test from "node:test";
import ts from "typescript";

const UI = new URL("..", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const ROOT = join(UI, "..");
const FORM_DIR = join(UI, "src", "components", "form");
const BARE = new Set(["input", "select", "textarea", "button"]);

const ALLOWLIST = [
  ["extensions/gtm/ui/CompanyList.tsx", 14],
  ["extensions/gtm/ui/GtmAccountBrief.tsx", 2],
  ["extensions/gtm/ui/GtmCatalog.tsx", 20],
  ["extensions/gtm/ui/GtmCompanyDetail.tsx", 8],
  ["extensions/gtm/ui/GtmEnrichmentControls.tsx", 2],
  ["extensions/gtm/ui/GtmManualValues.tsx", 10],
  ["extensions/gtm/ui/GtmPage.tsx", 2],
  ["extensions/gtm/ui/GtmRegistration.tsx", 21],
  ["extensions/gtm/ui/GtmResearchActivity.tsx", 1],
  ["extensions/gtm/ui/GtmResearchFields.tsx", 6],
  ["extensions/gtm/ui/GtmResearchLimits.tsx", 2],
  ["extensions/gtm/ui/GtmTechnologySelection.tsx", 8],
  ["extensions/gtm/ui/GtmTelemetryPanel.tsx", 3],
  ["extensions/workplace/ui/SettingsPanel.tsx", 12],
  ["extensions/workplace/ui/WorkplacePage.tsx", 8],
  ["ui/src/activity/IndexingTimings.tsx", 1],
  ["ui/src/activity/IngestMonitor.tsx", 2],
  ["ui/src/activity/SyncPreview.tsx", 7],
  ["ui/src/admin/AccessPanel.tsx", 18],
  ["ui/src/admin/AnswersPanel.tsx", 7],
  ["ui/src/admin/AuditPanel.tsx", 5],
  ["ui/src/admin/ContentGuardPanel.tsx", 9],
  ["ui/src/admin/ControlsPanel.tsx", 13],
  ["ui/src/admin/FleetPanel.tsx", 11],
  ["ui/src/admin/KnowledgeBaseAccessPanel.tsx", 6],
  ["ui/src/admin/ModelsPanel.tsx", 3],
  ["ui/src/admin/PooledKnowledgeBasesPanel.tsx", 18],
  ["ui/src/admin/PricesSection.tsx", 5],
  ["ui/src/admin/TelemetryPanel.tsx", 4],
  ["ui/src/admin/TraceExplorer.tsx", 11],
  ["ui/src/admin/UsagePanel.tsx", 4],
  ["ui/src/admin/WebResearchPanel.tsx", 2],
  ["ui/src/artifacts/ArtifactLearningPanel.tsx", 6],
  ["ui/src/artifacts/ArtifactRecords.tsx", 6],
  ["ui/src/artifacts/ArtifactsPanel.tsx", 34],
  ["ui/src/artifacts/CandidateReview.tsx", 19],
  ["ui/src/browser/ArchivedList.tsx", 2],
  ["ui/src/browser/ExportButton.tsx", 5],
  ["ui/src/browser/FileViewer.tsx", 14],
  ["ui/src/browser/OmitToggle.tsx", 1],
  ["ui/src/browser/RemoveButton.tsx", 1],
  ["ui/src/browser/ScopeToggle.tsx", 1],
  ["ui/src/browser/SourceBrowser.tsx", 9],
  ["ui/src/browser/views/CodeView.tsx", 1],
  ["ui/src/browser/views/DataViews.tsx", 6],
  ["ui/src/browser/views/MediaViews.tsx", 5],
  ["ui/src/browser/views/PdfView.tsx", 5],
  ["ui/src/chat/AnswerExtras.tsx", 2],
  ["ui/src/chat/AskAsYouAdd.tsx", 2],
  ["ui/src/chat/AttachButton.tsx", 2],
  ["ui/src/chat/ChatPanel.tsx", 29],
  ["ui/src/chat/CodeBlock.tsx", 1],
  ["ui/src/chat/FigureImage.tsx", 1],
  ["ui/src/chat/InventoryListing.tsx", 4],
  ["ui/src/chat/KeywordReference.tsx", 6],
  ["ui/src/chat/MicButton.tsx", 1],
  ["ui/src/chat/ModelDialog.tsx", 7],
  ["ui/src/chat/ModelRoutingSettings.tsx", 15],
  ["ui/src/chat/SourceStrip.tsx", 5],
  ["ui/src/components/ApiTokenDialog.tsx", 11],
  ["ui/src/components/CancelSyncButton.tsx", 1],
  ["ui/src/components/CopyLine.tsx", 1],
  ["ui/src/components/EmbeddingsPanel.tsx", 11],
  ["ui/src/components/EmptyState.tsx", 1],
  ["ui/src/components/ErrorBoundary.tsx", 1],
  ["ui/src/components/KnowledgeBasePanel.tsx", 3],
  ["ui/src/components/KnowledgeBaseSwitcher.tsx", 10],
  ["ui/src/components/LocalAccount.tsx", 6],
  ["ui/src/components/McpDialog.tsx", 3],
  ["ui/src/components/OverflowMenu.tsx", 2],
  ["ui/src/components/QuickAdd.tsx", 7],
  ["ui/src/components/RetrievalPanel.tsx", 5],
  ["ui/src/components/SourceRail.tsx", 9],
  ["ui/src/components/SuspendedNotice.tsx", 2],
  ["ui/src/components/Tiles.tsx", 2],
  ["ui/src/components/TopBar.tsx", 5],
  ["ui/src/components/UploadDrop.tsx", 3],
  ["ui/src/components/WorkflowPanel.tsx", 3],
  ["ui/src/components/WriteReceipts.tsx", 1],
  ["ui/src/config/ObjectEditor.tsx", 4],
  ["ui/src/graph/EntityCard.tsx", 12],
  ["ui/src/graph/EvidenceHistory.tsx", 6],
  ["ui/src/graph/GraphCanvas.tsx", 3],
  ["ui/src/graph/GraphLegend.tsx", 1],
  ["ui/src/graph/HorizonControls.tsx", 7],
  ["ui/src/graph/NodeInspector.tsx", 9],
  ["ui/src/graph/PilotEntityDetail.tsx", 8],
  ["ui/src/graph/PrivateCanvas.tsx", 53],
  ["ui/src/graph/PrivateCompositions.tsx", 18],
  ["ui/src/pages/ActivityPage.tsx", 11],
  ["ui/src/pages/AdminPage.tsx", 2],
  ["ui/src/pages/BuilderAsk.tsx", 11],
  ["ui/src/pages/BuilderCompanionHistory.tsx", 4],
  ["ui/src/pages/BuilderQuestions.tsx", 11],
  ["ui/src/pages/BuilderTopBar.tsx", 15],
  ["ui/src/pages/ConfigPage.tsx", 6],
  ["ui/src/pages/EvaluationPage.tsx", 5],
  ["ui/src/pages/GapsPage.tsx", 17],
  ["ui/src/pages/GraphPage.tsx", 18],
  ["ui/src/pages/KnowledgeBuilder.tsx", 54],
  ["ui/src/pages/Notebook.tsx", 12],
  ["ui/src/pages/SourcesPage.tsx", 11],
  ["ui/src/pages/SyncsPage.tsx", 31],
  ["ui/src/pages/TuningPage.tsx", 10],
  ["ui/src/pages/WatchesPage.tsx", 9],
  ["ui/src/pages/WorkspacePage.tsx", 1],
  ["ui/src/pages/builderViewport.tsx", 4],
  ["ui/src/shell/AppNav.tsx", 2],
  ["ui/src/shell/CommandBar.tsx", 1],
  ["ui/src/sources/AddSourceWizard.tsx", 32],
  ["ui/src/sources/Connections.tsx", 11],
  ["ui/src/sources/DirectoryBrowser.tsx", 7],
  ["ui/src/sources/LiveSources.tsx", 11],
  ["ui/src/sources/TablesPanel.tsx", 14],
];

function walk(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    if (entry.name === "node_modules" || entry.name === "dist") return [];
    const full = join(dir, entry.name);
    return entry.isDirectory() ? walk(full) : [full];
  });
}

function rel(file) {
  return relative(ROOT, file).split(sep).join("/");
}

function uiSources() {
  const roots = [join(UI, "src")];
  const extensions = join(ROOT, "extensions");
  if (existsSync(extensions)) {
    for (const entry of readdirSync(extensions, { withFileTypes: true })) {
      const ui = join(extensions, entry.name, "ui");
      if (entry.isDirectory() && existsSync(ui)) roots.push(ui);
    }
  }
  return roots.flatMap(walk).filter((file) => /\.(tsx|jsx)$/.test(file));
}

function bareElements(file) {
  const text = readFileSync(file, "utf8");
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.ES2021, true, ts.ScriptKind.TSX);
  const found = [];
  const visit = (node) => {
    if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
      const name = node.tagName.getText(source);
      if (BARE.has(name)) {
        const { line } = source.getLineAndCharacterOfPosition(node.getStart(source));
        found.push({ name, line: line + 1 });
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

function commentTokens(file) {
  const text = readFileSync(file, "utf8");
  const scanner = ts.createScanner(ts.ScriptTarget.ES2021, false, ts.LanguageVariant.Standard, text);
  let kind;
  const hits = [];
  while ((kind = scanner.scan()) !== ts.SyntaxKind.EndOfFileToken) {
    if (kind === ts.SyntaxKind.SingleLineCommentTrivia || kind === ts.SyntaxKind.MultiLineCommentTrivia) hits.push(scanner.getTokenText());
  }
  return hits;
}

const allowed = new Map(ALLOWLIST);

test("the allowlist is sorted, unique and positive", () => {
  const paths = ALLOWLIST.map(([path]) => path);
  assert.deepEqual(paths, [...paths].sort());
  assert.equal(new Set(paths).size, paths.length);
  for (const [, count] of ALLOWLIST) assert.ok(Number.isInteger(count) && count > 0);
});

test("no bare form element is used outside components/form", () => {
  const offenders = [];
  const stale = [];
  const seen = new Set();
  for (const file of uiSources()) {
    if (file.startsWith(FORM_DIR + sep)) continue;
    const path = rel(file);
    const found = bareElements(file);
    seen.add(path);
    const limit = allowed.get(path) ?? 0;
    if (found.length > limit) {
      offenders.push(`${path}: ${found.length} bare elements, ${limit} allowed (${found.slice(0, 3).map((f) => `<${f.name}> line ${f.line}`).join(", ")})`);
    } else if (found.length < limit) {
      stale.push(`${path}: allowlist says ${limit}, found ${found.length}; lower it`);
    }
  }
  for (const path of allowed.keys()) if (!seen.has(path)) stale.push(`${path}: in the allowlist but not a UI source file; remove it`);
  assert.deepEqual(offenders, [], "use the primitives from @pheasant/ui/components/form");
  assert.deepEqual(stale, [], "the allowlist only shrinks");
});

const PRIMITIVES = ["Button", "Checkbox", "Field", "Fieldset", "FormActions", "NumberInput", "SegmentedControl", "Select", "Switch", "TextArea", "TextInput"];

test("every primitive is exported from the barrel and has its own module", () => {
  const barrel = readFileSync(join(FORM_DIR, "index.ts"), "utf8");
  for (const name of PRIMITIVES) {
    assert.match(barrel, new RegExp(`export \\{[^}]*\\b${name}\\b[^}]*\\} from "\\./${name}"`), `${name} is not exported`);
    assert.ok(existsSync(join(FORM_DIR, `${name}.tsx`)), `${name}.tsx is missing`);
  }
  assert.match(barrel, /serviceErrorMessage/);
  assert.match(barrel, /import "\.\/form\.css"/);
});

test("primitives forward refs and pass native props through", () => {
  for (const name of PRIMITIVES.filter((n) => !["Field", "SegmentedControl", "FormActions", "Fieldset"].includes(n))) {
    const text = readFileSync(join(FORM_DIR, `${name}.tsx`), "utf8");
    assert.match(text, /forwardRef/, `${name} must forward its ref`);
    assert.match(text, /\.\.\.rest/, `${name} must spread native props`);
  }
});

test("semantics: switch, radiogroup, icon label, pending", () => {
  const read = (name) => readFileSync(join(FORM_DIR, `${name}.tsx`), "utf8");
  assert.match(read("Switch"), /role="switch"/);
  assert.match(read("Switch"), /aria-checked/);
  assert.match(read("SegmentedControl"), /role="radiogroup"/);
  assert.match(read("SegmentedControl"), /role="radio"/);
  for (const key of ["ArrowRight", "ArrowLeft", "Home", "End"]) assert.match(read("SegmentedControl"), new RegExp(key));
  const button = read("Button");
  assert.match(button, /variant: "icon"/);
  assert.match(button, /"aria-label": string/);
  assert.match(button, /aria-busy/);
  assert.match(button, /disabled=\{disabled \|\| pending\}/);
  const field = read("Field");
  for (const attr of ["htmlFor", "aria-hidden", 'role="alert"']) assert.ok(field.includes(attr), `Field lacks ${attr}`);
  const context = readFileSync(join(FORM_DIR, "fieldContext.ts"), "utf8");
  for (const attr of ["aria-describedby", "aria-invalid"]) assert.ok(context.includes(attr), `fieldContext lacks ${attr}`);
});

const css = readFileSync(join(FORM_DIR, "form.css"), "utf8");

test("form.css uses design tokens only", () => {
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/, "raw hex colour");
  assert.doesNotMatch(css, /\b(rgb|rgba|hsl|hsla|oklch|oklab)\(/, "raw colour function");
  const named = css.match(/(?:^|[;{\s])(?:color|background(?:-color)?|border(?:-[a-z]+)?-color|border|outline)\s*:\s*[^;{}]*\b(white|black|red|green|blue|gray|grey)\b/gm);
  assert.equal(named, null, "named colour");
  for (const match of css.matchAll(/border(?:-[a-z]+)*-radius\s*:\s*([^;]+);/g)) {
    assert.match(match[1].trim(), /^(var\(--radius[a-z-]*\)|0|50%|inherit)(\s+(var\(--radius[a-z-]*\)|0|50%|inherit))*$/, `radius ${match[1]}`);
  }
  for (const match of css.matchAll(/(?<![-\w])font-size\s*:\s*([^;]+);/g)) {
    const value = match[1].trim();
    const ok = /^max\((12|13|14|15|16)(\.\d+)?px, calc\(\d+(\.\d+)?px \* var\(--fs\)\)\)$/.test(value) || /^(inherit|var\(--[a-z-]+\))$/.test(value);
    assert.ok(ok, `font-size ${value}`);
    const floor = value.match(/^max\((\d+(?:\.\d+)?)px/);
    if (floor) assert.ok(Number(floor[1]) >= 12, `font-size floor ${value}`);
  }
  assert.doesNotMatch(css, /font-size\s*:\s*\d/, "bare px font size");
});

test("form.css sets target sizes, coarse-pointer sizes and the phone layout", () => {
  assert.match(css, /min-height:\s*24px/);
  assert.match(css, /@media \(pointer: coarse\)[\s\S]*min-height:\s*44px/);
  assert.match(css, /@media \(max-width: 860px\)[\s\S]*width:\s*100%/);
  assert.match(css, /flex-direction:\s*column/);
});

test("primitives carry no comments, and the guidelines exist", () => {
  for (const file of readdirSync(FORM_DIR).filter((name) => /\.(ts|tsx)$/.test(name))) {
    assert.deepEqual(commentTokens(join(FORM_DIR, file)), [], `${file} has a comment`);
  }
  assert.doesNotMatch(css, /\/\*/, "form.css has a comment");
  const docs = readFileSync(join(ROOT, "docs", "ui-guidelines.md"), "utf8");
  for (const name of PRIMITIVES) assert.ok(docs.includes(name), `ui-guidelines.md never mentions ${name}`);
  for (let n = 1; n <= 7; n++) assert.match(docs, new RegExp(`^## ${n}\\. `, "m"), `requirement ${n} is missing`);
  assert.match(docs, /forms\.test\.mjs/);
});

test("extension UIs resolve the form barrel through the @pheasant/ui alias", () => {
  const tsconfig = readFileSync(join(UI, "tsconfig.json"), "utf8");
  assert.match(tsconfig, /"@pheasant\/ui\/\*":\s*\["\.\/src\/\*"\]/);
  assert.match(tsconfig, /\.\.\/extensions\/\*\/ui/);
  assert.match(readFileSync(join(UI, "vite.config.ts"), "utf8"), /"@pheasant\/ui":/);
});
