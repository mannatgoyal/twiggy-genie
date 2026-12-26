import { useState, type FormEvent } from "react";
import { ApiError, api } from "../api/client";
import {
  ALLERGENS,
  CITIES,
  CITY_DEFAULT_COORDS,
  DIETS,
  type Diet,
  type UserAddress,
  type UserProfile,
} from "../types";

interface Props {
  user: UserProfile;
  addresses: UserAddress[];
  onClose: () => void;
  onUserUpdated: (user: UserProfile) => void;
  onAddressesUpdated: () => Promise<void>;
}

export function ProfileDrawer({
  user,
  addresses,
  onClose,
  onUserUpdated,
  onAddressesUpdated,
}: Props) {
  const [fullName, setFullName] = useState(user.full_name);
  const [city, setCity] = useState(user.city);
  const [diet, setDiet] = useState<Diet>(user.diet);
  const [allergens, setAllergens] = useState<string[]>(user.allergens);
  const [budget, setBudget] = useState(user.budget_default ? String(user.budget_default) : "");
  const [savingProfile, setSavingProfile] = useState(false);
  const [profileMsg, setProfileMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Address form
  const [label, setLabel] = useState("Work");
  const [addressLine, setAddressLine] = useState("");
  const [addrCity, setAddrCity] = useState(user.city);
  const [addingAddr, setAddingAddr] = useState(false);

  const toggleAllergen = (code: string) => {
    setAllergens((prev) =>
      prev.includes(code) ? prev.filter((a) => a !== code) : [...prev, code]
    );
  };

  const handleSaveProfile = async (e: FormEvent) => {
    e.preventDefault();
    setSavingProfile(true);
    setError(null);
    setProfileMsg(null);
    try {
      const trimmed = budget.trim();
      const updated = await api.updateMe({
        full_name: fullName,
        city,
        diet,
        allergens,
        budget_default: trimmed ? Number(trimmed) : undefined,
        clear_budget_default: !trimmed,
      });
      onUserUpdated(updated);
      setProfileMsg("Profile saved.");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not update profile.");
    } finally {
      setSavingProfile(false);
    }
  };

  const handleAddAddress = async (e: FormEvent) => {
    e.preventDefault();
    setAddingAddr(true);
    setError(null);
    try {
      const coords = CITY_DEFAULT_COORDS[addrCity] ?? CITY_DEFAULT_COORDS.Bengaluru;
      await api.createAddress({
        label,
        address_line: addressLine,
        city: addrCity,
        lat: coords.lat,
        lng: coords.lng,
        is_default: addresses.length === 0,
      });
      setAddressLine("");
      await onAddressesUpdated();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not add address.");
    } finally {
      setAddingAddr(false);
    }
  };

  const handleSetDefault = async (id: string) => {
    setError(null);
    try {
      await api.updateAddress(id, { is_default: true });
      await onAddressesUpdated();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not set default address.");
    }
  };

  const handleDeleteAddress = async (id: string) => {
    setError(null);
    try {
      await api.deleteAddress(id);
      await onAddressesUpdated();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Could not delete address (it may be referenced by an active preview)."
      );
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/40">
      <div className="flex h-full w-full max-w-md flex-col overflow-y-auto bg-white p-5 shadow-xl">
        <div className="mb-4 flex items-center justify-between border-b border-stone-200 pb-3">
          <h2 className="text-lg font-bold text-stone-900">Profile & Addresses</h2>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-stone-300 px-2.5 py-1 text-sm text-stone-600 hover:bg-stone-100"
          >
            Close
          </button>
        </div>

        {error && (
          <p className="mb-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
            {error}
          </p>
        )}
        {profileMsg && (
          <p className="mb-3 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-700">
            {profileMsg}
          </p>
        )}

        <form onSubmit={handleSaveProfile} className="space-y-3 border-b border-stone-200 pb-5">
          <div>
            <label className="mb-1 block text-xs font-medium text-stone-600">Full Name</label>
            <input
              type="text"
              required
              value={fullName}
              onChange={(e) => setFullName(e.target.value)}
              className="w-full rounded-lg border border-stone-300 px-3 py-1.5 text-sm"
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 block text-xs font-medium text-stone-600">City</label>
              <select
                value={city}
                onChange={(e) => setCity(e.target.value)}
                className="w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
              >
                {CITIES.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-stone-600">Diet</label>
              <select
                value={diet}
                onChange={(e) => setDiet(e.target.value as Diet)}
                className="w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
              >
                {DIETS.map((d) => (
                  <option key={d} value={d}>
                    {d}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-stone-600">Allergens</label>
            <div className="flex flex-wrap gap-1.5">
              {ALLERGENS.map((alg) => (
                <button
                  key={alg}
                  type="button"
                  onClick={() => toggleAllergen(alg)}
                  className={`rounded-full px-2.5 py-1 text-xs font-medium ${
                    allergens.includes(alg)
                      ? "bg-red-600 text-white"
                      : "bg-stone-100 text-stone-600 hover:bg-stone-200"
                  }`}
                >
                  {alg}
                </button>
              ))}
            </div>
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-stone-600">
              Default Budget (₹, blank to clear)
            </label>
            <input
              type="number"
              min={1}
              value={budget}
              onChange={(e) => setBudget(e.target.value)}
              className="w-full rounded-lg border border-stone-300 px-3 py-1.5 text-sm"
            />
          </div>
          <button
            type="submit"
            disabled={savingProfile}
            className="w-full rounded-lg bg-stone-900 py-2 text-sm font-semibold text-white hover:bg-stone-800 disabled:opacity-50"
          >
            {savingProfile ? "Saving…" : "Save Profile"}
          </button>
        </form>

        <div className="pt-5">
          <h3 className="mb-2 text-sm font-bold text-stone-900">Saved Delivery Addresses</h3>
          <ul className="space-y-2">
            {addresses.map((addr) => (
              <li
                key={addr.id}
                className="rounded-lg border border-stone-200 bg-stone-50 p-3 text-sm"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-stone-800">
                    {addr.label}{" "}
                    {addr.is_default && (
                      <span className="ml-1 rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-800">
                        Default
                      </span>
                    )}
                  </span>
                  <div className="flex gap-1.5">
                    {!addr.is_default && (
                      <button
                        type="button"
                        onClick={() => handleSetDefault(addr.id)}
                        className="text-xs font-medium text-orange-600 hover:underline"
                      >
                        Set default
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => handleDeleteAddress(addr.id)}
                      className="text-xs font-medium text-red-600 hover:underline"
                    >
                      Delete
                    </button>
                  </div>
                </div>
                <p className="mt-0.5 text-xs text-stone-600">
                  {addr.address_line}, {addr.city}
                </p>
              </li>
            ))}
          </ul>

          <form onSubmit={handleAddAddress} className="mt-4 space-y-2 rounded-lg border border-stone-200 p-3">
            <p className="text-xs font-semibold text-stone-700">Add Address</p>
            <div className="grid grid-cols-2 gap-2">
              <input
                type="text"
                required
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                placeholder="Label (Home/Work)"
                className="rounded-md border border-stone-300 px-2.5 py-1.5 text-sm"
              />
              <select
                value={addrCity}
                onChange={(e) => setAddrCity(e.target.value)}
                className="rounded-md border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              >
                {CITIES.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
            <input
              type="text"
              required
              value={addressLine}
              onChange={(e) => setAddressLine(e.target.value)}
              placeholder="Street address"
              className="w-full rounded-md border border-stone-300 px-2.5 py-1.5 text-sm"
            />
            <button
              type="submit"
              disabled={addingAddr}
              className="w-full rounded-md bg-orange-500 py-1.5 text-xs font-semibold text-white hover:bg-orange-600 disabled:opacity-50"
            >
              {addingAddr ? "Adding…" : "Add Address"}
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
