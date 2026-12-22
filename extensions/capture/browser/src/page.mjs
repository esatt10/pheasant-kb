import { capturePage } from "./capture-page.mjs";

globalThis.__pheasantPage = capturePage(document, window);
