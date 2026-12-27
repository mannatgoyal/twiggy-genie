import { useEffect, useRef, useState } from "react";
import { ApiError, api, setUnauthorizedHandler } from "./api/client";
import { AuthView } from "./components/AuthView";
import { BrowseView } from "./components/BrowseView";
import { CartViewPanel } from "./components/CartView";
import { ChatView } from "./components/ChatView";
import { OrdersView } from "./components/OrdersView";
import { ProfileDrawer } from "./components/ProfileDrawer";
import type { CartView, OrderSummary, UserAddress, UserProfile } from "./types";

type Tab = "chat" | "browse" | "cart" | "orders";

export default function App() {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [booting, setBooting] = useState(true);
  const [sessionNotice, setSessionNotice] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("chat");
  const [cart, setCart] = useState<CartView | null>(null);
  const [cartLoading, setCartLoading] = useState(false);
  const [cartError, setCartError] = useState<string | null>(null);
  const [manualCartSeq, setManualCartSeq] = useState(0);
  const cartFetchGenRef = useRef(0);
  const [addresses, setAddresses] = useState<UserAddress[]>([]);
  const [profileOpen, setProfileOpen] = useState(false);
  const [ordersRefresh, setOrdersRefresh] = useState(0);
  const [toast, setToast] = useState<string | null>(null);

  const resetCartState = () => {
    cartFetchGenRef.current += 1;
    setCart(null);
    setCartError(null);
    setCartLoading(false);
    setManualCartSeq(0);
  };

  const refreshCart = async () => {
    const reqGen = ++cartFetchGenRef.current;
    setCartLoading(true);
    try {
      const next = await api.getCart();
      if (cartFetchGenRef.current !== reqGen) return;
      setCart(next);
      setCartError(null);
    } catch (err) {
      if (cartFetchGenRef.current !== reqGen) return;
      // Preserve last known cart so a failed refresh never masquerades as empty.
      setCartError(
        err instanceof ApiError
          ? err.message
          : "Could not refresh cart. Showing last synced state."
      );
    } finally {
      if (cartFetchGenRef.current === reqGen) {
        setCartLoading(false);
      }
    }
  };

  const applyCartUpdate = (nextCart: CartView) => {
    // Invalidate any older in-flight GET /api/v1/cart so it cannot overwrite newer edits.
    cartFetchGenRef.current += 1;
    setCart(nextCart);
    setCartError(null);
    setCartLoading(false);
    setManualCartSeq((n) => n + 1);
  };

  const refreshAddresses = async () => {
    try {
      setAddresses(await api.listAddresses());
    } catch {
      setAddresses([]);
    }
  };

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setUser(null);
      resetCartState();
      setAddresses([]);
      setProfileOpen(false);
      setTab("chat");
      setSessionNotice("Your session expired. Please sign in again.");
    });
    return () => setUnauthorizedHandler(null);
  }, []);

  useEffect(() => {
    const init = async () => {
      try {
        // Restore session exclusively from HttpOnly cookie (never sessionStorage).
        const me = await api.getMe(false);
        setUser(me);
      } catch {
        setUser(null);
      } finally {
        setBooting(false);
      }
    };
    void init();
  }, []);

  useEffect(() => {
    if (user) {
      void refreshCart();
      void refreshAddresses();
    }
  }, [user?.id]);

  const handleOrderPlaced = async (order: OrderSummary) => {
    await refreshCart();
    setOrdersRefresh((n) => n + 1);
    setToast(`Order ${order.order_code} placed (₹${order.total_amount}).`);
    window.setTimeout(() => setToast(null), 5000);
  };

  const handleLogout = async () => {
    try {
      await api.logout();
    } finally {
      setUser(null);
      resetCartState();
      setAddresses([]);
      setProfileOpen(false);
      setTab("chat");
      setSessionNotice(null);
    }
  };

  if (booting) {
    return (
      <div className="flex min-h-screen items-center justify-center text-sm text-stone-500">
        Loading Twiggy Genie…
      </div>
    );
  }

  if (!user) {
    return (
      <AuthView
        notice={sessionNotice}
        onAuthenticated={(u) => {
          setSessionNotice(null);
          setUser(u);
        }}
      />
    );
  }

  const cartCount = cart?.item_count ?? 0;

  return (
    <div className="min-h-screen bg-stone-50">
      <header className="sticky top-0 z-30 border-b border-stone-200 bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-orange-500 text-xs font-bold text-white">
              TG
            </div>
            <div>
              <h1 className="text-sm font-bold text-stone-900">Twiggy Genie</h1>
              <p className="text-[11px] text-stone-500">
                {user.city} · {user.diet}
                {user.allergens.length > 0 ? ` · no ${user.allergens.join(", ")}` : ""}
              </p>
            </div>
          </div>

          <nav className="flex items-center gap-1 rounded-lg bg-stone-100 p-1 text-xs font-semibold">
            {(
              [
                ["chat", "Genie Chat"],
                ["browse", "Browse & Menu"],
                ["cart", `Cart${cartCount > 0 ? ` (${cartCount})` : ""}`],
                ["orders", "Orders"],
              ] as const
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                onClick={() => setTab(id)}
                className={`rounded-md px-3 py-1.5 transition ${
                  tab === id
                    ? "bg-white text-stone-900 shadow-sm"
                    : "text-stone-600 hover:text-stone-900"
                }`}
              >
                {label}
              </button>
            ))}
          </nav>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setProfileOpen(true)}
              className="rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-xs font-medium text-stone-700 hover:bg-stone-50"
            >
              Profile
            </button>
            <button
              type="button"
              onClick={() => void handleLogout()}
              className="rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-xs font-medium text-stone-600 hover:bg-stone-100"
            >
              Logout
            </button>
          </div>
        </div>
      </header>

      {toast && (
        <div className="mx-auto mt-3 max-w-7xl px-4">
          <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2 text-sm font-medium text-emerald-800">
            {toast}
          </div>
        </div>
      )}

      <main className="mx-auto max-w-7xl px-4 py-5">
        {tab === "chat" && (
          <ChatView
            cart={cart}
            cartLoading={cartLoading}
            cartError={cartError}
            manualCartSeq={manualCartSeq}
            onCartChanged={refreshCart}
            onCartUpdated={applyCartUpdate}
            onOrderPlaced={handleOrderPlaced}
            onOpenCartTab={() => setTab("cart")}
          />
        )}
        {tab === "browse" && (
          <BrowseView user={user} onCartChanged={refreshCart} />
        )}
        {tab === "cart" && (
          <CartViewPanel
            cart={cart}
            cartLoading={cartLoading}
            cartError={cartError}
            addresses={addresses}
            onCartChanged={refreshCart}
            onCartUpdated={applyCartUpdate}
            onOrderPlaced={handleOrderPlaced}
          />
        )}
        {tab === "orders" && <OrdersView refreshToken={ordersRefresh} />}
      </main>

      {profileOpen && (
        <ProfileDrawer
          user={user}
          addresses={addresses}
          onClose={() => setProfileOpen(false)}
          onUserUpdated={(updated) => setUser(updated)}
          onAddressesUpdated={refreshAddresses}
        />
      )}
    </div>
  );
}
