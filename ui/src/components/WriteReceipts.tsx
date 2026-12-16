import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { latency, stageLabel, type Receipt } from "../activity/receipt";
import { dismissReceipt, useReceipts } from "../state/receipts";

/** A searchable receipt stays on screen this long, then leaves the stack. */
const SHOW_SEARCHABLE_MS = 45_000;

function tone(receipt: Receipt): string {
  if (receipt.stage === "searchable") return receipt.catchingUp ? "busy" : "ok";
  if (receipt.stage === "removed") return "ok";
  if (["unconfirmed", "failed", "superseded"].includes(receipt.stage)) return "warn";
  return "busy";
}

/**
 * The receipts of this tab's writes, wherever the person is: "Received" the
 * moment the server answered, "Searchable now" once a search will find it
 * (`activity/receipt.ts` holds the rule). Fixed at the corner of the page so
 * a write made from a dialog that closed still says where it stands.
 */
export function WriteReceipts() {
  const { receipts } = useReceipts();
  const [now, setNow] = useState(() => Date.now());
  const live = receipts.some((receipt) => receipt.stage === "searchable");
  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(() => setNow(Date.now()), 5000);
    return () => window.clearInterval(timer);
  }, [live]);
  const shown = receipts.filter(
    (receipt) => receipt.stage !== "searchable" || now - (receipt.searchableAt ?? now) < SHOW_SEARCHABLE_MS,
  );
  if (!shown.length) return null;
  return (
    <ul className="receipt-stack" aria-label="Your recent writes" role="status">
      {shown.slice(0, 4).map((receipt) => (
        <ReceiptRow key={receipt.id} receipt={receipt} />
      ))}
    </ul>
  );
}

export function ReceiptRow({ receipt }: { receipt: Receipt }) {
  const took = latency(receipt);
  return (
    <li className="receipt" data-stage={receipt.stage} data-token={receipt.token?.token ?? ""}>
      <span className={`state-chip state-chip--${tone(receipt)} receipt__stage`}>{stageLabel(receipt)}</span>
      <span className="receipt__label">{receipt.label}</span>
      <span className="receipt__meta muted small">
        {receipt.detail ??
          (receipt.stage === "searchable"
            ? took
              ? `in ${took}`
              : ""
            : receipt.stage === "received"
              ? "indexing; a search will find it once this says Searchable now"
              : "")}
      </span>
      <span className="receipt__actions">
        {receipt.stage === "unconfirmed" ? (
          <Link className="link-button small" to="/activity">
            Activity
          </Link>
        ) : null}
        <button
          type="button"
          className="btn btn--small btn--quiet btn--icon"
          aria-label={`Dismiss ${receipt.label}`}
          onClick={() => dismissReceipt(receipt.id)}
        >
          ✕
        </button>
      </span>
    </li>
  );
}
