import { GlobalWorkerOptions, TextLayer, getDocument } from "pdfjs-dist";
import type { PDFDocumentProxy } from "pdfjs-dist";
import PdfWorker from "pdfjs-dist/build/pdf.worker.min.mjs?worker";

let worker: Worker | null = null;

const RANGE_CHUNK = 256 * 1024;

export function loadPdf(
  source: ArrayBuffer | { url: string; headers: Record<string, string> },
): Promise<PDFDocumentProxy> {
  if (!worker) {
    worker = new PdfWorker();
    GlobalWorkerOptions.workerPort = worker;
  }
  const params =
    source instanceof ArrayBuffer
      ? { data: source }
      : {
          url: source.url,
          httpHeaders: source.headers,
          rangeChunkSize: RANGE_CHUNK,
          disableAutoFetch: true,
        };
  return getDocument({ ...params, isEvalSupported: false }).promise;
}

export { TextLayer };
export type { PDFDocumentProxy };
