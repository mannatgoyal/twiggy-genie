import { useState } from "react";
import { ApiError, api } from "../api/client";
import type { CartView } from "../types";

interface Props {
  cart: CartView | null;
  loading: boolean;
  error: string | null;
  chatBusy: boolean;
  onRetry: () => Promise<void>;
  onCartUpdated: (nextCart: CartView) => void;
  onOpenCartTab: () => void;
  className?: string;
}

export function LiveCartPanel({
  cart,
  loading,
  error,
  chatBusy,
  onRetry,
  onCartUpdated,
  onOpenCartTab,
  className = "",
}: Props) {
  const [mutating, setMutating] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const controlsDisabled = mutating || chatBusy;
  const hasItems = Boolean(cart && cart.items.length > 0);

  const runMutation = async (fn: () => Promise<CartView>) => {
    if (controlsDisabled) return;
    setActionError(null);
    setMutating(true);
    try {
      const updated = await fn();
      onCartUpdated(updated);
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.message : "Cart update failed. Please try again."
      );
    } finally {
      setMutating(false);
    }
  };

  return (
    <aside
      aria-label="Live cart"
      className={`flex flex-col rounded-xl border border-stone-200 bg-white shadow-sm ${className}`}
    >
      {/* Header */}
      <div className="flex items-start justify-between gap-2 border-b border-stone-200 px-3.5 py-3">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-bold text-stone-900">Live Cart</h2>
            {cart && cart.item_count > 0 && (
              <span className="shrink-0 rounded-full bg-orange-100 px-2 py-0.5 text-[10px] font-semibold text-orange-800 tabular-nums">
                {cart.item_count} {cart.item_count === 1 ? "item" : "items"}
              </span>
            )}
          </div>
          {hasItems && cart?.restaurant_name ? (
            <div className="mt-0.5 flex items-center gap-1.5 min-w-0">
              <p
                className="truncate text-xs font-medium text-stone-700"
                title={cart.restaurant_name}
              >
                {cart.restaurant_name}
              </p>
              {cart.is_open !== null && (
                <span
                  className={`shrink-0 rounded px-1.5 py-0.5 text-[9px] font-semibold uppercase ${
                    cart.is_open
                      ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                      : "bg-red-50 text-red-700 ring-1 ring-red-200"
                  }`}
                >
                  {cart.is_open ? "Open" : "Closed"}
                </span>
              )}
            </div>
          ) : (
            <p className="mt-0.5 text-[11px] text-stone-500">
              Updates live with Genie
            </p>
          )}
        </div>

        <div className="flex shrink-0 flex-col items-end gap-1">
          {hasItems && (
            <button
              type="button"
              disabled={controlsDisabled}
              onClick={() => void runMutation(() => api.clearCart())}
              className="text-[11px] font-medium text-red-600 hover:underline disabled:cursor-not-allowed disabled:opacity-40"
            >
              Clear
            </button>
          )}
          {(loading || mutating) && (
            <span className="text-[10px] text-orange-600">
              {mutating ? "Saving…" : "Updating…"}
            </span>
          )}
        </div>
      </div>

      {/* Stale / refresh error notice */}
      {error && (
        <div
          role="alert"
          className="mx-3 mt-2.5 flex items-start justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-900"
        >
          <span className="min-w-0 flex-1 break-words">
            {error}
            {cart ? " Showing last synced cart." : ""}
          </span>
          <button
            type="button"
            disabled={loading}
            onClick={() => void onRetry()}
            className="shrink-0 rounded border border-amber-300 bg-white px-2 py-0.5 text-[10px] font-semibold text-amber-900 hover:bg-amber-100 disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      )}

      {/* Mutation error notice */}
      {actionError && (
        <div
          role="alert"
          className="mx-3 mt-2.5 rounded-lg border border-red-200 bg-red-50 px-2.5 py-2 text-[11px] text-red-700 break-words"
        >
          {actionError}
        </div>
      )}

      {/* Body */}
      <div className="flex-1 overflow-y-auto px-3.5 py-3 max-h-[42vh] xl:max-h-[48vh]">
        {loading && !cart ? (
          <p className="py-6 text-center text-xs text-stone-400">
            Loading cart…
          </p>
        ) : !hasItems || !cart ? (
          <div className="py-6 text-center">
            <p className="text-xs font-medium text-stone-700">Your cart is empty</p>
            <p className="mt-1 text-[11px] text-stone-500">
              Ask Genie to add dishes or switch to Browse &amp; Menu.
            </p>
          </div>
        ) : (
          <ul className="space-y-3">
            {cart.items.map((item) => (
              <li
                key={item.dish_id}
                className="border-b border-stone-100 pb-2.5 last:border-b-0 last:pb-0"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <p
                      className="break-words text-xs font-semibold text-stone-900"
                      title={item.name}
                    >
                      {item.name}
                    </p>
                    <p className="mt-0.5 text-[10px] text-stone-500 tabular-nums">
                      <span className="font-mono text-stone-400">{item.dish_id}</span>{" "}
                      · ₹{item.unit_price} each
                    </p>
                  </div>
                  <span className="shrink-0 whitespace-nowrap text-xs font-semibold text-stone-900 tabular-nums">
                    ₹{item.line_total}
                  </span>
                </div>

                <div className="mt-2 flex items-center justify-between gap-2">
                  <div className="inline-flex items-center gap-1.5">
                    <button
                      type="button"
                      aria-label={`Decrease quantity of ${item.name}`}
                      disabled={controlsDisabled}
                      onClick={() =>
                        void runMutation(() =>
                          item.quantity <= 1
                            ? api.removeCartItem(item.dish_id)
                            : api.updateCartItem(item.dish_id, item.quantity - 1)
                        )
                      }
                      className="h-6 w-6 rounded border border-stone-300 text-xs font-medium text-stone-700 hover:bg-stone-100 disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      −
                    </button>
                    <span className="min-w-[1.5rem] text-center text-xs font-semibold text-stone-900 tabular-nums">
                      {item.quantity}
                    </span>
                    <button
                      type="button"
                      aria-label={`Increase quantity of ${item.name}`}
                      disabled={controlsDisabled || item.quantity >= 50}
                      onClick={() =>
                        void runMutation(() =>
                          api.updateCartItem(item.dish_id, item.quantity + 1)
                        )
                      }
                      className="h-6 w-6 rounded border border-stone-300 text-xs font-medium text-stone-700 hover:bg-stone-100 disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      +
                    </button>
                  </div>
                  <button
                    type="button"
                    aria-label={`Remove ${item.name}`}
                    disabled={controlsDisabled}
                    onClick={() =>
                      void runMutation(() => api.removeCartItem(item.dish_id))
                    }
                    className="text-[11px] font-medium text-red-600 hover:underline disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    Remove
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* Footer Totals & Checkout Link */}
      {hasItems && cart && (
        <div className="space-y-2.5 border-t border-stone-200 px-3.5 py-3">
          <dl className="space-y-1 text-xs">
            <div className="flex justify-between gap-2 text-stone-600">
              <dt>Subtotal</dt>
              <dd className="whitespace-nowrap tabular-nums">₹{cart.subtotal}</dd>
            </div>
            <div className="flex justify-between gap-2 text-stone-600">
              <dt>Delivery fee</dt>
              <dd className="whitespace-nowrap tabular-nums">
                {cart.estimated_delivery_fee === 0
                  ? "Free"
                  : `₹${cart.estimated_delivery_fee}`}
              </dd>
            </div>
            <div className="flex justify-between gap-2 text-stone-600">
              <dt>Tax (5%)</dt>
              <dd className="whitespace-nowrap tabular-nums">₹{cart.estimated_tax}</dd>
            </div>
            <div className="flex justify-between gap-2 border-t border-stone-100 pt-1.5 text-sm font-bold text-stone-900">
              <dt>Total</dt>
              <dd className="whitespace-nowrap tabular-nums">
                ₹{cart.estimated_total}
              </dd>
            </div>
          </dl>

          {cart.is_open === false && (
            <p className="rounded-md border border-red-200 bg-red-50 px-2.5 py-1.5 text-[11px] text-red-700">
              This restaurant is currently closed and cannot accept orders.
            </p>
          )}

          {cart.requires_high_value_confirm && (
            <p className="rounded-md border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800">
              Order exceeds ₹2,000. Explicit high-value confirmation required at preview.
            </p>
          )}

          {chatBusy && (
            <p className="text-[10px] text-stone-500">
              Cart edits pause while Genie completes the active turn.
            </p>
          )}

          <button
            type="button"
            disabled={controlsDisabled}
            onClick={onOpenCartTab}
            className="w-full rounded-lg bg-orange-500 px-3 py-2 text-xs font-semibold text-white hover:bg-orange-600 disabled:cursor-not-allowed disabled:bg-stone-300"
          >
            Review &amp; Checkout
          </button>
        </div>
      )}
    </aside>
  );
}
