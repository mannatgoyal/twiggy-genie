import { useEffect, useState } from "react";
import type { OrderPreview } from "../types";

interface Props {
  preview: OrderPreview;
  submitting: boolean;
  error: string | null;
  onConfirm: (highValueConfirmed: boolean) => void;
  onDismiss: () => void;
}

export function ConfirmationCard({
  preview,
  submitting,
  error,
  onConfirm,
  onDismiss,
}: Props) {
  const [hvChecked, setHvChecked] = useState(false);
  const [secondsLeft, setSecondsLeft] = useState(() =>
    Math.max(0, Math.floor((new Date(preview.expires_at).getTime() - Date.now()) / 1000))
  );

  useEffect(() => {
    setHvChecked(false);
    const update = () => {
      const rem = Math.max(
        0,
        Math.floor((new Date(preview.expires_at).getTime() - Date.now()) / 1000)
      );
      setSecondsLeft(rem);
    };
    update();
    const id = window.setInterval(update, 1000);
    return () => window.clearInterval(id);
  }, [preview.preview_id, preview.expires_at]);

  const expired = secondsLeft <= 0;
  const mins = Math.floor(secondsLeft / 60);
  const secs = String(secondsLeft % 60).padStart(2, "0");
  const canConfirm =
    !expired &&
    !submitting &&
    (!preview.requires_high_value_confirm || hvChecked);

  return (
    <div className="rounded-xl border border-amber-300 bg-amber-50/70 p-4 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-amber-200 pb-2">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-amber-800">
            Explicit Confirmation Required
          </p>
          <h3 className="text-base font-semibold text-stone-900">
            {preview.restaurant.name}{" "}
            <span className="text-xs font-normal text-stone-500">
              ({preview.restaurant.id}
              {preview.restaurant.cuisine ? ` · ${preview.restaurant.cuisine}` : ""}
              {preview.restaurant.city ? ` · ${preview.restaurant.city}` : ""})
            </span>
          </h3>
          <p className="mt-0.5 text-xs text-stone-600">
            Deliver to <strong>{preview.address.label}</strong>:{" "}
            {preview.address.address_line}
            {preview.address.city ? `, ${preview.address.city}` : ""}
          </p>
        </div>
        <span
          className={`rounded-full px-2.5 py-1 text-xs font-medium ${
            expired
              ? "bg-red-100 text-red-700"
              : "bg-white text-amber-900 ring-1 ring-amber-200"
          }`}
        >
          {expired ? "Preview expired" : `Expires in ${mins}:${secs}`}
        </span>
      </div>

      {preview.warnings.length > 0 && (
        <ul className="mt-2.5 space-y-1">
          {preview.warnings.map((w, idx) => (
            <li
              key={idx}
              className="rounded-md border border-amber-300 bg-amber-100/80 px-2.5 py-1.5 text-xs font-medium text-amber-950"
            >
              {w}
            </li>
          ))}
        </ul>
      )}

      {preview.items && preview.items.length > 0 && (
        <ul className="mt-3 space-y-1 text-sm text-stone-700">
          {preview.items.map((item) => (
            <li key={item.dish_id} className="flex justify-between">
              <span>
                {item.name} × {item.quantity}{" "}
                <span className="text-xs text-stone-400">({item.dish_id})</span>
              </span>
              <span>₹{item.line_total}</span>
            </li>
          ))}
        </ul>
      )}

      <dl className="mt-3 space-y-1 border-t border-amber-200 pt-2 text-sm">
        <div className="flex justify-between text-stone-600">
          <dt>Subtotal</dt>
          <dd>₹{preview.subtotal}</dd>
        </div>
        <div className="flex justify-between text-stone-600">
          <dt>Delivery fee</dt>
          <dd>{preview.delivery_fee === 0 ? "Free" : `₹${preview.delivery_fee}`}</dd>
        </div>
        <div className="flex justify-between text-stone-600">
          <dt>Tax (5%)</dt>
          <dd>₹{preview.tax}</dd>
        </div>
        <div className="flex justify-between pt-1 text-base font-bold text-stone-900">
          <dt>Total (COD)</dt>
          <dd>₹{preview.total_amount}</dd>
        </div>
        <div className="flex justify-between text-xs text-stone-500">
          <dt>Estimated delivery time</dt>
          <dd>
            {preview.eta_minutes} min (prep {preview.max_prep_minutes}m + travel{" "}
            {preview.travel_minutes}m)
          </dd>
        </div>
      </dl>

      {preview.requires_high_value_confirm && (
        <label
          className={`mt-3 flex items-start gap-2.5 rounded-lg border border-red-300 bg-red-50 p-3 text-sm text-red-900 ${
            submitting ? "cursor-not-allowed opacity-75" : "cursor-pointer"
          }`}
        >
          <input
            type="checkbox"
            checked={hvChecked}
            disabled={submitting}
            onChange={(e) => setHvChecked(e.target.checked)}
            className="mt-0.5 h-4 w-4 accent-red-600 disabled:cursor-not-allowed"
          />
          <span>
            <strong>High-value order warning (above ₹2,000):</strong> I explicitly
            confirm placing this order for <strong>₹{preview.total_amount}</strong>{" "}
            Cash on Delivery.
          </span>
        </label>
      )}

      {error && (
        <p className="mt-3 rounded-lg bg-red-100 px-3 py-2 text-sm text-red-800">
          {error}
        </p>
      )}

      <div className="mt-4 flex flex-wrap items-center justify-end gap-2">
        <button
          type="button"
          onClick={onDismiss}
          disabled={submitting}
          className="rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm font-medium text-stone-700 hover:bg-stone-50 disabled:opacity-50"
        >
          Cancel Preview
        </button>
        <button
          type="button"
          disabled={!canConfirm}
          onClick={() => onConfirm(preview.requires_high_value_confirm ? hvChecked : false)}
          className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-emerald-700 disabled:cursor-not-allowed disabled:bg-stone-300"
        >
          {submitting ? "Placing order…" : "Confirm & Place Order"}
        </button>
      </div>
    </div>
  );
}
