import { useEffect, useState } from "react";
import { ApiError, api } from "../api/client";
import type { CartView, OrderPreview, OrderSummary, UserAddress } from "../types";
import { ConfirmationCard } from "./ConfirmationCard";

interface Props {
  cart: CartView | null;
  cartLoading?: boolean;
  cartError?: string | null;
  addresses: UserAddress[];
  onCartChanged: () => Promise<void>;
  onCartUpdated?: (nextCart: CartView) => void;
  onOrderPlaced: (order: OrderSummary) => Promise<void>;
}

export function CartViewPanel({
  cart,
  cartLoading = false,
  cartError = null,
  addresses,
  onCartChanged,
  onCartUpdated,
  onOrderPlaced,
}: Props) {
  const [selectedAddressId, setSelectedAddressId] = useState<string>("");
  const [preview, setPreview] = useState<OrderPreview | null>(null);
  const [loading, setLoading] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const def = addresses.find((a) => a.is_default) ?? addresses[0];
    if (def && !selectedAddressId) {
      setSelectedAddressId(def.id);
    }
  }, [addresses, selectedAddressId]);

  const mutate = async (fn: () => Promise<CartView>) => {
    setError(null);
    setLoading(true);
    // Any cart modification invalidates pending previews server-side.
    setPreview(null);
    try {
      const updated = await fn();
      if (onCartUpdated) {
        onCartUpdated(updated);
      } else {
        await onCartChanged();
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Cart update failed.");
    } finally {
      setLoading(false);
    }
  };

  const handlePreview = async () => {
    setError(null);
    setLoading(true);
    try {
      const p = await api.previewOrder(selectedAddressId || undefined);
      setPreview(p);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not preview order.");
    } finally {
      setLoading(false);
    }
  };

  const handleConfirm = async (highValueConfirmed: boolean) => {
    if (!preview) return;
    setConfirming(true);
    setError(null);
    try {
      const order = await api.placeOrder({
        confirmation_id: preview.confirmation_id,
        high_value_confirmed: highValueConfirmed,
      });
      setPreview(null);
      await onOrderPlaced(order);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Order placement failed.");
    } finally {
      setConfirming(false);
    }
  };

  if (!cart || cart.items.length === 0) {
    return (
      <div className="rounded-xl border border-stone-200 bg-white p-10 text-center text-stone-500">
        {cartError ? (
          <div className="space-y-3">
            <p className="text-sm text-amber-800">{cartError}</p>
            <button
              type="button"
              disabled={cartLoading}
              onClick={() => void onCartChanged()}
              className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-1.5 text-xs font-semibold text-amber-900 hover:bg-amber-100 disabled:opacity-50"
            >
              Retry
            </button>
          </div>
        ) : cartLoading ? (
          "Loading cart…"
        ) : (
          "Your cart is empty. Browse restaurants or ask Twiggy Genie to add dishes."
        )}
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-2xl space-y-4">
      {cartError && (
        <div className="flex items-center justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2 text-xs text-amber-900">
          <span>{cartError} Showing last synced cart.</span>
          <button
            type="button"
            disabled={cartLoading}
            onClick={() => void onCartChanged()}
            className="shrink-0 rounded border border-amber-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-amber-900 hover:bg-amber-100 disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      )}
      <div className="rounded-xl border border-stone-200 bg-white p-5 shadow-sm">
        <div className="mb-3 flex items-center justify-between border-b border-stone-200 pb-3">
          <div>
            <h2 className="text-lg font-bold text-stone-900">
              {cart.restaurant_name ?? "Your Cart"}
            </h2>
            {cart.restaurant_id && (
              <p className="text-xs text-stone-500">
                {cart.restaurant_id} ·{" "}
                {cart.is_open === true
                  ? "Open"
                  : cart.is_open === false
                    ? "Closed"
                    : "Status unavailable"}
              </p>
            )}
          </div>
          <button
            type="button"
            disabled={loading}
            onClick={() => void mutate(() => api.clearCart())}
            className="text-xs font-medium text-red-600 hover:underline"
          >
            Clear Cart
          </button>
        </div>

        <ul className="space-y-3">
          {cart.items.map((item) => (
            <li
              key={item.dish_id}
              className="flex flex-wrap items-center justify-between gap-2 border-b border-stone-100 pb-3 last:border-b-0"
            >
              <div>
                <p className="text-sm font-semibold text-stone-900">
                  {item.name}{" "}
                  <span className="font-mono text-[10px] font-normal text-stone-400">
                    {item.dish_id}
                  </span>
                </p>
                <p className="text-xs text-stone-500">
                  ₹{item.unit_price} each · {item.prep_minutes} min
                </p>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={loading}
                  onClick={() =>
                    void mutate(() =>
                      item.quantity <= 1
                        ? api.removeCartItem(item.dish_id)
                        : api.updateCartItem(item.dish_id, item.quantity - 1)
                    )
                  }
                  className="h-7 w-7 rounded border border-stone-300 text-sm hover:bg-stone-100"
                >
                  −
                </button>
                <span className="w-6 text-center text-sm font-semibold">
                  {item.quantity}
                </span>
                <button
                  type="button"
                  disabled={loading || item.quantity >= 50}
                  onClick={() =>
                    void mutate(() =>
                      api.updateCartItem(item.dish_id, item.quantity + 1)
                    )
                  }
                  className="h-7 w-7 rounded border border-stone-300 text-sm hover:bg-stone-100"
                >
                  +
                </button>
                <span className="w-16 text-right text-sm font-semibold text-stone-900">
                  ₹{item.line_total}
                </span>
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => void mutate(() => api.removeCartItem(item.dish_id))}
                  className="text-xs text-red-500 hover:underline"
                >
                  Remove
                </button>
              </div>
            </li>
          ))}
        </ul>

        <dl className="mt-4 space-y-1 border-t border-stone-200 pt-3 text-sm">
          <div className="flex justify-between text-stone-600">
            <dt>Subtotal</dt>
            <dd>₹{cart.subtotal}</dd>
          </div>
          <div className="flex justify-between text-stone-600">
            <dt>Delivery fee (free ≥ ₹500)</dt>
            <dd>
              {cart.estimated_delivery_fee === 0
                ? "Free"
                : `₹${cart.estimated_delivery_fee}`}
            </dd>
          </div>
          <div className="flex justify-between text-stone-600">
            <dt>Tax (5%)</dt>
            <dd>₹{cart.estimated_tax}</dd>
          </div>
          <div className="flex justify-between pt-1 text-base font-bold text-stone-900">
            <dt>Estimated Total</dt>
            <dd>₹{cart.estimated_total}</dd>
          </div>
        </dl>

        {cart.requires_high_value_confirm && (
          <p className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
            This order exceeds ₹2,000. Explicit high-value confirmation will be required after previewing.
          </p>
        )}

        <div className="mt-4 flex flex-wrap items-center gap-2">
          <select
            value={selectedAddressId}
            onChange={(e) => {
              setSelectedAddressId(e.target.value);
              setPreview(null);
            }}
            className="flex-1 rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm"
          >
            {addresses.length === 0 && <option value="">No saved addresses</option>}
            {addresses.map((a) => (
              <option key={a.id} value={a.id}>
                {a.label} — {a.address_line} ({a.city})
              </option>
            ))}
          </select>
          <button
            type="button"
            disabled={loading || addresses.length === 0}
            onClick={() => void handlePreview()}
            className="rounded-lg bg-orange-500 px-4 py-2 text-sm font-semibold text-white hover:bg-orange-600 disabled:bg-stone-300"
          >
            {loading ? "Loading…" : "Preview Order"}
          </button>
        </div>

        {error && !preview && (
          <p className="mt-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
            {error}
          </p>
        )}
      </div>

      {preview && (
        <ConfirmationCard
          preview={preview}
          submitting={confirming}
          error={error}
          onConfirm={(hv) => void handleConfirm(hv)}
          onDismiss={() => setPreview(null)}
        />
      )}
    </div>
  );
}
