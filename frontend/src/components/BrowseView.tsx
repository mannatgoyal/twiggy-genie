import { useEffect, useState } from "react";
import { ApiError, api } from "../api/client";
import { CUISINES, type Dish, type Restaurant, type UserProfile } from "../types";

interface Props {
  user: UserProfile;
  onCartChanged: () => Promise<void>;
}

export function BrowseView({ user, onCartChanged }: Props) {
  const [restaurants, setRestaurants] = useState<Restaurant[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Filters
  const [query, setQuery] = useState("");
  const [cuisine, setCuisine] = useState("");
  const [openOnly, setOpenOnly] = useState(true);
  const [maxPriceBand, setMaxPriceBand] = useState<string>("");

  // Menu state
  const [selectedRest, setSelectedRest] = useState<Restaurant | null>(null);
  const [dishes, setDishes] = useState<Dish[]>([]);
  const [loadingMenu, setLoadingMenu] = useState(false);
  const [dishQuery, setDishQuery] = useState("");
  const [jainOnly, setJainOnly] = useState(false);
  const [maxPrice, setMaxPrice] = useState("");
  const [quantities, setQuantities] = useState<Record<string, number>>({});
  const [switchConflict, setSwitchConflict] = useState<{
    dish: Dish;
    qty: number;
    message: string;
  } | null>(null);

  const loadRestaurants = async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.searchRestaurants({
        query: query.trim() || undefined,
        cuisine: cuisine || undefined,
        open_only: openOnly,
        max_price_band: maxPriceBand ? Number(maxPriceBand) : undefined,
        limit: 30,
      });
      setRestaurants(data.restaurants);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load restaurants.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadRestaurants();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user.city, user.diet, openOnly, cuisine, maxPriceBand]);

  const openMenu = async (rest: Restaurant) => {
    setSelectedRest(rest);
    setLoadingMenu(true);
    setError(null);
    setNotice(null);
    try {
      const data = await api.getMenu(rest.id, {
        query: dishQuery.trim() || undefined,
        jain_only: jainOnly,
        max_price: maxPrice ? Number(maxPrice) : undefined,
      });
      setDishes(data.dishes);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load menu.");
      setDishes([]);
    } finally {
      setLoadingMenu(false);
    }
  };

  const handleAdd = async (dish: Dish, clearIfDiff = false) => {
    const qty = quantities[dish.id] ?? 1;
    setError(null);
    setNotice(null);
    try {
      await api.addToCart({
        dish_id: dish.id,
        quantity: qty,
        mode: "add",
        clear_if_different_restaurant: clearIfDiff,
      });
      setSwitchConflict(null);
      setNotice(`Added ${dish.name} (${dish.id}) × ${qty} to cart.`);
      await onCartChanged();
    } catch (err) {
      if (err instanceof ApiError && err.code === "CART_RESTAURANT_MISMATCH") {
        setSwitchConflict({ dish, qty, message: err.message });
      } else {
        setError(err instanceof ApiError ? err.message : "Could not add dish to cart.");
      }
    }
  };

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-stone-200 bg-white p-4 shadow-sm">
        <div className="flex flex-wrap items-center gap-2">
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={`Search in ${user.city}…`}
            className="min-w-[200px] flex-1 rounded-lg border border-stone-300 px-3 py-1.5 text-sm"
          />
          <select
            value={cuisine}
            onChange={(e) => setCuisine(e.target.value)}
            className="rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
          >
            <option value="">All cuisines</option>
            {CUISINES.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
          <select
            value={maxPriceBand}
            onChange={(e) => setMaxPriceBand(e.target.value)}
            className="rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
          >
            <option value="">Any price band</option>
            <option value="1">₹ (Band 1)</option>
            <option value="2">₹₹ (Band 2)</option>
            <option value="3">₹₹₹ (Band 3)</option>
          </select>
          <label className="flex items-center gap-1.5 text-sm text-stone-700">
            <input
              type="checkbox"
              checked={openOnly}
              onChange={(e) => setOpenOnly(e.target.checked)}
            />
            Open only
          </label>
          <button
            type="button"
            onClick={() => void loadRestaurants()}
            className="rounded-lg bg-stone-900 px-3.5 py-1.5 text-sm font-medium text-white hover:bg-stone-800"
          >
            Search
          </button>
        </div>
        <p className="mt-2 text-xs text-stone-500">
          Server-enforced profile filters: <strong>{user.city}</strong> · diet{" "}
          <strong>{user.diet}</strong>
          {user.allergens.length > 0 && (
            <>
              {" "}
              · excluding allergens: <strong>{user.allergens.join(", ")}</strong>
            </>
          )}
        </p>
      </div>

      {error && (
        <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-700">
          {notice}
        </div>
      )}

      {switchConflict && (
        <div className="rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900">
          <p className="font-semibold">Different restaurant in cart</p>
          <p className="mt-1">{switchConflict.message}</p>
          <div className="mt-3 flex gap-2">
            <button
              type="button"
              onClick={() => void handleAdd(switchConflict.dish, true)}
              className="rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-amber-700"
            >
              Clear Cart & Add {switchConflict.dish.name}
            </button>
            <button
              type="button"
              onClick={() => setSwitchConflict(null)}
              className="rounded-lg border border-amber-400 bg-white px-3 py-1.5 text-xs font-medium text-amber-900"
            >
              Keep Current Cart
            </button>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[1fr_1.2fr]">
        {/* Restaurant list */}
        <div className="space-y-2.5 max-h-[68vh] overflow-y-auto pr-1">
          {loading && <p className="text-sm text-stone-400">Loading restaurants…</p>}
          {!loading && restaurants.length === 0 && (
            <p className="rounded-lg border border-stone-200 bg-white p-4 text-sm text-stone-500">
              No matching restaurants found in {user.city}.
            </p>
          )}
          {restaurants.map((r) => (
            <button
              key={r.id}
              type="button"
              onClick={() => void openMenu(r)}
              className={`w-full rounded-xl border p-3.5 text-left transition ${
                selectedRest?.id === r.id
                  ? "border-orange-400 bg-orange-50/60 shadow-sm"
                  : "border-stone-200 bg-white hover:border-stone-300"
              }`}
            >
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h3 className="font-semibold text-stone-900">
                    {r.name}{" "}
                    <span className="text-xs font-normal text-stone-400">({r.id})</span>
                  </h3>
                  <p className="text-xs text-stone-500">
                    {r.cuisine} · {r.rating}★ · {"₹".repeat(r.price_band)} · {r.open_hours}
                  </p>
                </div>
                <span
                  className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                    r.is_open
                      ? "bg-emerald-100 text-emerald-800"
                      : "bg-stone-200 text-stone-600"
                  }`}
                >
                  {r.is_open ? "Open" : "Closed"}
                </span>
              </div>
              {r.untrusted_description && (
                <p className="mt-2 rounded border border-stone-200 bg-stone-50 px-2 py-1 text-[11px] text-stone-500">
                  <span className="font-semibold uppercase text-stone-400">
                    Untrusted merchant note{r.description_flagged ? " (flagged)" : ""}:{" "}
                  </span>
                  {r.untrusted_description}
                </p>
              )}
            </button>
          ))}
        </div>

        {/* Menu Panel */}
        <div className="rounded-xl border border-stone-200 bg-white p-4 shadow-sm max-h-[68vh] overflow-y-auto">
          {!selectedRest ? (
            <p className="py-16 text-center text-sm text-stone-400">
              Select a restaurant to browse its safety-filtered menu.
            </p>
          ) : (
            <>
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-stone-200 pb-3">
                <div>
                  <h3 className="text-lg font-bold text-stone-900">
                    {selectedRest.name}{" "}
                    <span className="text-xs font-normal text-stone-400">
                      ({selectedRest.id})
                    </span>
                  </h3>
                  <p className="text-xs text-stone-500">
                    {selectedRest.cuisine} · {selectedRest.is_open ? "Open" : "Closed — ordering blocked"}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <input
                    type="text"
                    value={dishQuery}
                    onChange={(e) => setDishQuery(e.target.value)}
                    placeholder="Filter dish…"
                    className="w-28 rounded border border-stone-300 px-2 py-1"
                  />
                  <input
                    type="number"
                    min={1}
                    value={maxPrice}
                    onChange={(e) => setMaxPrice(e.target.value)}
                    placeholder="Max ₹"
                    className="w-20 rounded border border-stone-300 px-2 py-1"
                  />
                  <label className="flex items-center gap-1">
                    <input
                      type="checkbox"
                      checked={jainOnly}
                      onChange={(e) => setJainOnly(e.target.checked)}
                    />
                    Jain
                  </label>
                  <button
                    type="button"
                    onClick={() => void openMenu(selectedRest)}
                    className="rounded bg-stone-800 px-2.5 py-1 font-medium text-white"
                  >
                    Apply
                  </button>
                </div>
              </div>

              {loadingMenu ? (
                <p className="text-sm text-stone-400">Loading menu…</p>
              ) : dishes.length === 0 ? (
                <p className="text-sm text-stone-500">
                  No safe dishes match your current filters and profile.
                </p>
              ) : (
                <ul className="space-y-2.5">
                  {dishes.map((dish) => (
                    <li
                      key={dish.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-stone-200 p-3"
                    >
                      <div>
                        <p className="text-sm font-semibold text-stone-900">
                          {dish.name}{" "}
                          <span className="font-mono text-[10px] font-normal text-stone-400">
                            {dish.id}
                          </span>
                        </p>
                        <p className="text-xs text-stone-500">
                          ₹{dish.price} · {dish.prep_minutes} min · {dish.rating}★ · spice{" "}
                          {dish.spice_level}/5 · {dish.veg_type}
                          {dish.jain_friendly ? " · Jain" : ""}
                        </p>
                        {dish.allergens.length > 0 && (
                          <div className="mt-1 flex flex-wrap gap-1">
                            {dish.allergens.map((alg) => (
                              <span
                                key={alg}
                                className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-800"
                              >
                                {alg}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                      <div className="flex items-center gap-1.5">
                        <input
                          type="number"
                          min={1}
                          max={50}
                          value={quantities[dish.id] ?? 1}
                          onChange={(e) =>
                            setQuantities((prev) => ({
                              ...prev,
                              [dish.id]: Math.max(1, Math.min(50, Number(e.target.value) || 1)),
                            }))
                          }
                          className="w-14 rounded border border-stone-300 px-2 py-1 text-center text-xs"
                        />
                        <button
                          type="button"
                          disabled={!selectedRest.is_open}
                          onClick={() => void handleAdd(dish)}
                          className="rounded-lg bg-orange-500 px-3 py-1.5 text-xs font-semibold text-white hover:bg-orange-600 disabled:bg-stone-300"
                        >
                          Add
                        </button>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
