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
                {o.restaurant_name} · ₹{o.total_amount}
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
                    {selected.restaurant_name} ({selected.restaurant_id}) · Total ₹
                    {selected.total_amount}
                  </p>
                </div>
                <span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${badge(selected.status)}`}>
                  {selected.status}
                </span>
              </div>

              {selected.items && selected.items.length > 0 && (
                <div>
                  <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-stone-500">
                    Items Snapshot
                  </h4>
                  <ul className="space-y-1 text-sm text-stone-700">
                    {selected.items.map((item) => (
                      <li key={item.dish_id} className="flex justify-between">
                        <span>
                          {item.dish_name} × {item.quantity}{" "}
                          <span className="font-mono text-[10px] text-stone-400">
                            ({item.dish_id})
                          </span>
                        </span>
                        <span>₹{item.line_total}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {selected.events && selected.events.length > 0 && (
                <div>
                  <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-stone-500">
                    Timeline
                  </h4>
                  <ol className="space-y-1.5 text-xs text-stone-600">
                    {selected.events.map((ev, idx) => (
                      <li key={idx} className="flex items-center justify-between">
                        <span className="font-semibold text-stone-800">{ev.status}</span>
                        <span>{new Date(ev.created_at).toLocaleString()}</span>
                      </li>
                    ))}
                  </ol>
                </div>
              )}

              {(selected.status === "PLACED" || selected.status === "CONFIRMED") && (
                <div className="rounded-lg border border-red-200 bg-red-50/70 p-3">
                  <p className="mb-2 text-xs font-semibold text-red-800">
                    Cancel Order (allowed while PLACED or CONFIRMED)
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
