import { useEffect, useState } from "react";
import { ApiError, api } from "../api/client";
import type { OrderSummary } from "../types";

interface Props {
  refreshToken: number;
}

export function OrdersView({ refreshToken }: Props) {
  const [orders, setOrders] = useState<OrderSummary[]>([]);
  const [selected, setSelected] = useState<OrderSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [reason, setReason] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadOrders = async () => {
    setLoading(true);
    setError(null);
    try {
      const list = await api.listOrders();
      setOrders(list);
      if (selected) {
        const updated = await api.trackOrder(selected.order_id);
        setSelected(updated);
        setOrders((prev) =>
          prev.map((o) => (o.order_id === updated.order_id ? updated : o))
        );
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load orders.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadOrders();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshToken]);

  const handleSelect = async (orderId: string) => {
    setError(null);
    try {
      const detail = await api.trackOrder(orderId);
      setSelected(detail);
      setOrders((prev) =>
        prev.map((o) => (o.order_id === detail.order_id ? detail : o))
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not track order.");
    }
  };

  const handleCancel = async (orderId: string) => {
    setCancelling(true);
    setError(null);
    try {
      const updated = await api.cancelOrder(orderId, reason.trim() || undefined);
      setSelected(updated);
      setReason("");
      await loadOrders();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not cancel order.");
    } finally {
      setCancelling(false);
    }
  };

  const badge = (status: string) => {
    if (status === "CANCELLED") return "bg-red-100 text-red-700";
    if (status === "DELIVERED") return "bg-emerald-100 text-emerald-800";
    return "bg-orange-100 text-orange-800";
  };

  return (
    <div className="space-y-4">
      {error && (
        <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
          {error}
        </div>
      )}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[1fr_1.2fr]">
        <div className="space-y-2.5">
          {loading && <p className="text-sm text-stone-400">Loading orders…</p>}
          {!loading && orders.length === 0 && (
            <div className="rounded-xl border border-stone-200 bg-white p-8 text-center text-sm text-stone-500">
              No orders yet.
            </div>
          )}
          {orders.map((o) => (
            <button
              key={o.order_id}
              type="button"
              onClick={() => void handleSelect(o.order_id)}
              className={`w-full rounded-xl border p-4 text-left transition ${
                selected?.order_id === o.order_id
                  ? "border-orange-400 bg-orange-50/50"
                  : "border-stone-200 bg-white hover:border-stone-300"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono text-sm font-bold text-stone-900">
                  {o.order_code}
                </span>
                <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${badge(o.status)}`}>
                  {o.status}
                </span>
              </div>
              <p className="mt-1 text-xs text-stone-600">
                {o.restaurant.name ?? o.restaurant.id} · ₹{o.total_amount}
              </p>
            </button>
          ))}
        </div>

        <div className="rounded-xl border border-stone-200 bg-white p-5 shadow-sm">
          {!selected ? (
            <p className="py-12 text-center text-sm text-stone-400">
              Select an order to view its tracking timeline and items.
            </p>
          ) : (
            <div className="space-y-4">
              <div className="flex items-center justify-between border-b border-stone-200 pb-3">
                <div>
                  <h3 className="font-mono text-lg font-bold text-stone-900">
                    {selected.order_code}
                  </h3>
                  <p className="text-xs text-stone-500">
                    {selected.restaurant.name ?? selected.restaurant.id} ({selected.restaurant.id}
                    {selected.restaurant.city ? ` · ${selected.restaurant.city}` : ""}) · Total ₹
                    {selected.total_amount}
                  </p>
                  {selected.delivery_address && (
                    <p className="mt-0.5 text-xs text-stone-500">
                      Deliver to{" "}
                      <strong>{selected.delivery_address.label ?? "Saved address"}</strong>
                      {selected.delivery_address.address_line
                        ? `: ${selected.delivery_address.address_line}`
                        : ""}
                      {selected.delivery_address.city
                        ? `, ${selected.delivery_address.city}`
                        : ""}
                    </p>
                  )}
                </div>
                <span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${badge(selected.status)}`}>
                  {selected.status}
                </span>
              </div>

              {selected.cancelled_reason && (
                <p className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
                  Cancellation reason: {selected.cancelled_reason}
                </p>
              )}

              {selected.items.length > 0 && (
                <div>
                  <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-stone-500">
                    Items Snapshot
                  </h4>
                  <ul className="space-y-1 text-sm text-stone-700">
                    {selected.items.map((item) => (
                      <li key={item.dish_id} className="flex justify-between">
                        <span>
                          {item.name} × {item.quantity}{" "}
                          <span className="font-mono text-[10px] text-stone-400">
                            ({item.dish_id})
                          </span>
                        </span>
                        <span>₹{item.line_total}</span>
                      </li>
                    ))}
                  </ul>
                  <dl className="mt-2 space-y-0.5 border-t border-stone-100 pt-2 text-xs text-stone-600">
                    <div className="flex justify-between">
                      <dt>Subtotal</dt>
                      <dd>₹{selected.subtotal}</dd>
                    </div>
                    <div className="flex justify-between">
                      <dt>Delivery fee</dt>
                      <dd>{selected.delivery_fee === 0 ? "Free" : `₹${selected.delivery_fee}`}</dd>
                    </div>
                    <div className="flex justify-between">
                      <dt>Tax</dt>
                      <dd>₹{selected.tax}</dd>
                    </div>
                    <div className="flex justify-between font-semibold text-stone-900">
                      <dt>Total ({selected.payment_method})</dt>
                      <dd>₹{selected.total_amount}</dd>
                    </div>
                  </dl>
                </div>
              )}

              {selected.timeline.length > 0 && (
                <div>
                  <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-stone-500">
                    Timeline
                  </h4>
                  <ol className="space-y-1.5 text-xs text-stone-600">
                    {selected.timeline.map((ev, idx) => (
                      <li key={idx} className="flex flex-wrap items-center justify-between gap-2">
                        <span>
                          <span className="font-semibold text-stone-800">{ev.status}</span>
                          {ev.note ? <span className="text-stone-500"> — {ev.note}</span> : null}
                        </span>
                        <span>
                          {ev.timestamp
                            ? new Date(ev.timestamp).toLocaleString()
                            : "Timestamp unavailable"}
                        </span>
                      </li>
                    ))}
                  </ol>
                </div>
              )}

              {(selected.status === "PLACED" || selected.status === "ACCEPTED") && (
                <div className="rounded-lg border border-red-200 bg-red-50/70 p-3">
                  <p className="mb-2 text-xs font-semibold text-red-800">
                    Cancel Order (allowed while PLACED or ACCEPTED)
                  </p>
                  <div className="flex gap-2">
                    <input
                      type="text"
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                      placeholder="Optional reason…"
                      className="flex-1 rounded border border-red-200 bg-white px-2.5 py-1.5 text-xs"
                    />
                    <button
                      type="button"
                      disabled={cancelling}
                      onClick={() => void handleCancel(selected.order_id)}
                      className="rounded-lg bg-red-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-700 disabled:opacity-50"
                    >
                      {cancelling ? "Cancelling…" : "Cancel Order"}
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
