import type {
  CartView,
  ChatTurnResponse,
  ConversationDetail,
  ConversationSummary,
  Diet,
  Dish,
  OrderPreview,
  OrderSummary,
  Restaurant,
  UserAddress,
  UserProfile,
} from "../types";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    details: Record<string, unknown> = {}
  ) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

type UnauthorizedHandler = () => void;
let unauthorizedHandler: UnauthorizedHandler | null = null;

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler;
}

async function request<T>(
  path: string,
  options: RequestInit = {},
  { notifyUnauthorized = true }: { notifyUnauthorized?: boolean } = {}
): Promise<T> {
  const headers: Record<string, string> = {
    ...(options.headers as Record<string, string> | undefined),
  };
  if (options.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }

  // Browser authentication relies exclusively on the HttpOnly session cookie.
  // No JWT is ever stored in sessionStorage/localStorage or exposed to JS.
  const response = await fetch(path, {
    ...options,
    headers,
    credentials: "include",
  });

  if (response.status === 204) {
    return undefined as T;
  }

  let body: { ok?: boolean; data?: T; error?: { code?: string; message?: string; details?: Record<string, unknown> } } | null =
    null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }

  if (!response.ok || !body || body.ok === false) {
    const code = body?.error?.code ?? `HTTP_${response.status}`;
    const message =
      body?.error?.message ?? `Request failed with HTTP ${response.status}.`;
    const details = body?.error?.details ?? {};
    if (response.status === 401 && notifyUnauthorized && unauthorizedHandler) {
      unauthorizedHandler();
    }
    throw new ApiError(response.status, code, message, details);
  }

  return body.data as T;
}

export const api = {
  // Auth
  async register(payload: {
    email: string;
    password: string;
    full_name: string;
    city: string;
    diet: Diet;
    allergens: string[];
    budget_default?: number;
  }): Promise<{ user: UserProfile }> {
    return request<{ user: UserProfile }>(
      "/api/v1/auth/register",
      { method: "POST", body: JSON.stringify(payload) },
      { notifyUnauthorized: false }
    );
  },

  async login(payload: {
    email: string;
    password: string;
  }): Promise<{ user: UserProfile }> {
    return request<{ user: UserProfile }>(
      "/api/v1/auth/login",
      { method: "POST", body: JSON.stringify(payload) },
      { notifyUnauthorized: false }
    );
  },

  async logout(): Promise<void> {
    await request(
      "/api/v1/auth/logout",
      { method: "POST" },
      { notifyUnauthorized: false }
    );
  },

  // Profile & Addresses
  getMe: (notifyUnauthorized = true) =>
    request<UserProfile>("/api/v1/me", {}, { notifyUnauthorized }),
  updateMe: (payload: {
    full_name?: string;
    diet?: Diet;
    city?: string;
    budget_default?: number;
    clear_budget_default?: boolean;
    allergens?: string[];
  }) => request<UserProfile>("/api/v1/me", { method: "PATCH", body: JSON.stringify(payload) }),

  listAddresses: () => request<UserAddress[]>("/api/v1/addresses"),
  createAddress: (payload: {
    label: string;
    address_line: string;
    city: string;
    lat: number;
    lng: number;
    is_default: boolean;
  }) =>
    request<UserAddress>("/api/v1/addresses", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateAddress: (
    id: string,
    payload: { is_default?: boolean; label?: string; address_line?: string }
  ) =>
    request<UserAddress>(`/api/v1/addresses/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteAddress: (id: string) =>
    request<void>(`/api/v1/addresses/${id}`, { method: "DELETE" }),

  // Catalog
  searchRestaurants(params: {
    cuisine?: string;
    query?: string;
    open_only?: boolean;
    min_rating?: number;
    max_price_band?: number;
    diet?: string;
    limit?: number;
  }) {
    const qs = new URLSearchParams();
    if (params.cuisine) qs.set("cuisine", params.cuisine);
    if (params.query) qs.set("query", params.query);
    if (params.open_only !== undefined) qs.set("open_only", String(params.open_only));
    if (params.min_rating !== undefined) qs.set("min_rating", String(params.min_rating));
    if (params.max_price_band !== undefined)
      qs.set("max_price_band", String(params.max_price_band));
    if (params.diet) qs.set("diet", params.diet);
    qs.set("limit", String(params.limit ?? 30));
    return request<{ restaurants: Restaurant[]; total?: number }>(
      `/api/v1/restaurants?${qs.toString()}`
    );
  },

  getMenu(
    restaurantId: string,
    params: {
      query?: string;
      veg_type?: string;
      jain_only?: boolean;
      max_price?: number;
      max_spice?: number;
      sort_by?: "rating" | "price" | "prep_minutes";
    } = {}
  ) {
    const qs = new URLSearchParams();
    if (params.query) qs.set("query", params.query);
    if (params.veg_type) qs.set("veg_type", params.veg_type);
    if (params.jain_only) qs.set("jain_only", "true");
    if (params.max_price !== undefined) qs.set("max_price", String(params.max_price));
    if (params.max_spice !== undefined) qs.set("max_spice", String(params.max_spice));
    if (params.sort_by) qs.set("sort_by", params.sort_by);
    return request<{ restaurant: Restaurant; dishes: Dish[]; filtered_out_count?: number }>(
      `/api/v1/restaurants/${restaurantId}/menu?${qs.toString()}`
    );
  },

  // Cart
  getCart: () => request<CartView>("/api/v1/cart"),
  addToCart: (payload: {
    dish_id: string;
    quantity: number;
    mode?: "add" | "set";
    clear_if_different_restaurant?: boolean;
  }) =>
    request<CartView>("/api/v1/cart/items", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateCartItem: (dishId: string, quantity: number) =>
    request<CartView>(`/api/v1/cart/items/${dishId}`, {
      method: "PATCH",
      body: JSON.stringify({ quantity }),
    }),
  removeCartItem: (dishId: string) =>
    request<CartView>(`/api/v1/cart/items/${dishId}`, { method: "DELETE" }),
  clearCart: () => request<CartView>("/api/v1/cart", { method: "DELETE" }),

  // Orders
  previewOrder: (addressId?: string | null) =>
    request<OrderPreview>("/api/v1/orders/preview", {
      method: "POST",
      body: JSON.stringify(addressId ? { address_id: addressId } : {}),
    }),
  placeOrder: (payload: {
    confirmation_id: string;
    high_value_confirmed: boolean;
    payment_method?: "COD";
  }) =>
    request<OrderSummary>("/api/v1/orders", {
      method: "POST",
      body: JSON.stringify({ ...payload, payment_method: "COD" }),
    }),
  listOrders: () => request<OrderSummary[]>("/api/v1/orders"),
  trackOrder: (orderRef: string) =>
    request<OrderSummary>(`/api/v1/orders/${encodeURIComponent(orderRef)}`),
  cancelOrder: (orderRef: string, reason?: string) =>
    request<OrderSummary>(`/api/v1/orders/${encodeURIComponent(orderRef)}/cancel`, {
      method: "POST",
      body: JSON.stringify(reason ? { reason } : {}),
    }),

  // Chat & Conversations
  listConversations: () => request<ConversationSummary[]>("/api/v1/conversations"),
  createConversation: (title?: string) =>
    request<ConversationSummary>("/api/v1/conversations", {
      method: "POST",
      body: JSON.stringify(title ? { title } : {}),
    }),
  getConversation: (conversationId: string) =>
    request<ConversationDetail>(`/api/v1/conversations/${conversationId}`),
  sendChat: (payload: { message: string; conversation_id?: string | null }) =>
    request<ChatTurnResponse>("/api/v1/chat", {
      method: "POST",
      body: JSON.stringify(
        payload.conversation_id
          ? { message: payload.message, conversation_id: payload.conversation_id }
          : { message: payload.message }
      ),
    }),
  confirmChatOrder: (payload: {
    confirmation_id: string;
    conversation_id?: string | null;
    high_value_confirmed: boolean;
  }) =>
    request<OrderSummary>("/api/v1/chat/confirm", {
      method: "POST",
      body: JSON.stringify({
        confirmation_id: payload.confirmation_id,
        conversation_id: payload.conversation_id ?? undefined,
        high_value_confirmed: payload.high_value_confirmed,
        payment_method: "COD",
      }),
    }),
};
