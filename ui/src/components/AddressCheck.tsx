import type { CheckedAddress } from "../api/types";
import { offerSays } from "../browser/moments";
import { addressText } from "../activity/loadModel";
import { Button } from "./form";

export function addressesIn(text: string): string[] {
  return [...new Set(text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean))];
}

export function canAdd(found: CheckedAddress[]): boolean {
  return !found.length || found.some((one) => one.readable);
}

export function AddressCheck({ checking, found, onSignIn, onRetry, onRemove }: {
  checking: boolean;
  found: CheckedAddress[];
  onSignIn: (address: string) => void;
  onRetry: () => void;
  onRemove: (address: string) => void;
}) {
  if (!checking && !found.length) return null;
  return (
    <div className="address-check" role="status">
      {!found.length ? <p className="muted small">Checking…</p> : null}
      <ul>
        {found.map((one) => (
          <li key={one.address} className="address-check__row" data-readable={one.readable}>
            <span className={`state-chip state-chip--${one.readable ? (one.unchecked ? "warn" : "ok") : "error"}`}>
              {one.readable ? (one.unchecked ? "Not checked" : "Readable") : "Can't read"}
            </span>
            <span className="address-check__text">
              <span className="address-check__address">{one.address}</span>
              <span className="muted small">{one.media ? offerSays(one.media) : addressText(one)}</span>
            </span>
            {!one.readable && one.fix === "sign_in" ? <Button size="small" onClick={() => onSignIn(one.address)}>Sign in</Button> : null}
            {!one.readable && one.fix === "retry" ? <Button size="small" onClick={onRetry}>Try again</Button> : null}
            {!one.readable && found.length > 1 ? (
              <Button size="small" variant="ghost" aria-label={`Remove ${one.address}`} onClick={() => onRemove(one.address)}>Remove</Button>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}
