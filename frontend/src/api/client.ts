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
  StreamErrorEvent,
  StreamMessageStartEvent,
  StreamStatusEvent,
  StreamTextDeltaEvent,
  StreamToolResultEvent,
  StreamToolStartEvent,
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

function isRecord(val: unknown): val is Record<string, unknown> {
  return typeof val === "object" && val !== null && !Array.isArray(val);
}

function mismatch(label: string, detail: string): never {
  throw new ApiError(502, "CONTRACT_MISMATCH", `Invalid ${label} response: ${detail}`);
}

function reqString(obj: Record<string, unknown>, key: string, label: string): string {
  const v = obj[key];
  if (typeof v !== "string") mismatch(label, `expected string '${key}'`);
  return v;
}

function optString(obj: Record<string, unknown>, key: string): string | null {
  const v = obj[key];
  return typeof v === "string" ? v : null;
}

function reqNumber(obj: Record<string, unknown>, key: string, label: string): number {
  const v = obj[key];
  if (typeof v !== "number" || Number.isNaN(v)) mismatch(label, `expected number '${key}'`);
  return v;
}

function reqBool(obj: Record<string, unknown>, key: string, label: string): boolean {
  const v = obj[key];
  if (typeof v !== "boolean") mismatch(label, `expected boolean '${key}'`);
  return v;
}

export function validateCartView(raw: unknown): CartView {
  if (!isRecord(raw)) mismatch("cart", "expected object");
  if (!Array.isArray(raw.items)) mismatch("cart", "expected array 'items'");
  const items = raw.items.map((entry, idx) => {
    if (!isRecord(entry)) mismatch(`cart.items[${idx}]`, "expected object");
    return {
      dish_id: reqString(entry, "dish_id", `cart.items[${idx}]`),
      name: reqString(entry, "name", `cart.items[${idx}]`),
      veg_type: typeof entry.veg_type === "string" ? entry.veg_type : "veg",
      jain_friendly: Boolean(entry.jain_friendly),
      spice_level: typeof entry.spice_level === "number" ? entry.spice_level : undefined,
      allergens: Array.isArray(entry.allergens)
        ? entry.allergens.filter((a): a is string => typeof a === "string")
        : [],
      unit_price: reqNumber(entry, "unit_price", `cart.items[${idx}]`),
      prep_minutes: typeof entry.prep_minutes === "number" ? entry.prep_minutes : 0,
      quantity: reqNumber(entry, "quantity", `cart.items[${idx}]`),
      line_total: reqNumber(entry, "line_total", `cart.items[${idx}]`),
    };
  });
  return {
    cart_id: reqString(raw, "cart_id", "cart"),
    restaurant_id: optString(raw, "restaurant_id"),
    restaurant_name: optString(raw, "restaurant_name"),
    is_open: typeof raw.is_open === "boolean" ? raw.is_open : null,
    items,
    item_count: reqNumber(raw, "item_count", "cart"),
    subtotal: reqNumber(raw, "subtotal", "cart"),
    estimated_delivery_fee: reqNumber(raw, "estimated_delivery_fee", "cart"),
    estimated_tax: reqNumber(raw, "estimated_tax", "cart"),
    estimated_total: reqNumber(raw, "estimated_total", "cart"),
    requires_high_value_confirm: reqBool(raw, "requires_high_value_confirm", "cart"),
  };
}

export function validateOrderPreview(raw: unknown): OrderPreview {
  if (!isRecord(raw)) mismatch("order_preview", "expected object");
  if (!isRecord(raw.restaurant)) mismatch("order_preview", "expected object 'restaurant'");
  if (!isRecord(raw.address)) mismatch("order_preview", "expected object 'address'");
  if (!Array.isArray(raw.items)) mismatch("order_preview", "expected array 'items'");
  const items = raw.items.map((entry, idx) => {
    if (!isRecord(entry)) mismatch(`order_preview.items[${idx}]`, "expected object");
    return {
      dish_id: reqString(entry, "dish_id", `order_preview.items[${idx}]`),
      name: reqString(entry, "name", `order_preview.items[${idx}]`),
      unit_price: reqNumber(entry, "unit_price", `order_preview.items[${idx}]`),
      quantity: reqNumber(entry, "quantity", `order_preview.items[${idx}]`),
      line_total: reqNumber(entry, "line_total", `order_preview.items[${idx}]`),
      prep_minutes: typeof entry.prep_minutes === "number" ? entry.prep_minutes : undefined,
      veg_type: typeof entry.veg_type === "string" ? entry.veg_type : undefined,
      jain_friendly: typeof entry.jain_friendly === "boolean" ? entry.jain_friendly : undefined,
      allergens: Array.isArray(entry.allergens)
        ? entry.allergens.filter((a): a is string => typeof a === "string")
        : undefined,
    };
  });
  return {
    preview_id: reqString(raw, "preview_id", "order_preview"),
    confirmation_id: reqString(raw, "confirmation_id", "order_preview"),
    expires_at: reqString(raw, "expires_at", "order_preview"),
    restaurant: {
      id: reqString(raw.restaurant, "id", "order_preview.restaurant"),
      name: reqString(raw.restaurant, "name", "order_preview.restaurant"),
      city: typeof raw.restaurant.city === "string" ? raw.restaurant.city : "",
      cuisine: typeof raw.restaurant.cuisine === "string" ? raw.restaurant.cuisine : "",
    },
    address: {
      id: reqString(raw.address, "id", "order_preview.address"),
      label: typeof raw.address.label === "string" ? raw.address.label : "Delivery",
      address_line:
        typeof raw.address.address_line === "string" ? raw.address.address_line : "",
      city: typeof raw.address.city === "string" ? raw.address.city : "",
    },
    items,
    subtotal: reqNumber(raw, "subtotal", "order_preview"),
    delivery_fee: reqNumber(raw, "delivery_fee", "order_preview"),
    tax: reqNumber(raw, "tax", "order_preview"),
    total_amount: reqNumber(raw, "total_amount", "order_preview"),
    max_prep_minutes: reqNumber(raw, "max_prep_minutes", "order_preview"),
    travel_minutes: reqNumber(raw, "travel_minutes", "order_preview"),
    eta_minutes: reqNumber(raw, "eta_minutes", "order_preview"),
    requires_high_value_confirm: reqBool(raw, "requires_high_value_confirm", "order_preview"),
    warnings: Array.isArray(raw.warnings)
      ? raw.warnings.filter((w): w is string => typeof w === "string")
      : [],
  };
}

export function validateOrderSummary(raw: unknown): OrderSummary {
  if (!isRecord(raw)) mismatch("order", "expected object");
  if (!isRecord(raw.restaurant)) mismatch("order", "expected object 'restaurant'");
  const addrRaw = isRecord(raw.delivery_address) ? raw.delivery_address : null;
  const items = Array.isArray(raw.items)
    ? raw.items.map((entry, idx) => {
        if (!isRecord(entry)) mismatch(`order.items[${idx}]`, "expected object");
        return {
          dish_id: reqString(entry, "dish_id", `order.items[${idx}]`),
          name: reqString(entry, "name", `order.items[${idx}]`),
          unit_price: reqNumber(entry, "unit_price", `order.items[${idx}]`),
          quantity: reqNumber(entry, "quantity", `order.items[${idx}]`),
          line_total: reqNumber(entry, "line_total", `order.items[${idx}]`),
        };
      })
    : [];
  const timeline = Array.isArray(raw.timeline)
    ? raw.timeline
        .filter(isRecord)
        .map((ev) => ({
          status: typeof ev.status === "string" ? ev.status : "UNKNOWN",
          note: optString(ev, "note"),
          timestamp: optString(ev, "timestamp"),
        }))
    : [];
  return {
    order_id: reqString(raw, "order_id", "order"),
    order_code: reqString(raw, "order_code", "order"),
    status: reqString(raw, "status", "order"),
    restaurant: {
      id: reqString(raw.restaurant, "id", "order.restaurant"),
      name: optString(raw.restaurant, "name"),
      city: optString(raw.restaurant, "city"),
    },
    delivery_address: addrRaw
      ? {
          label: optString(addrRaw, "label"),
          address_line: optString(addrRaw, "address_line"),
          city: optString(addrRaw, "city"),
          lat: typeof addrRaw.lat === "number" ? addrRaw.lat : null,
          lng: typeof addrRaw.lng === "number" ? addrRaw.lng : null,
        }
      : null,
    items,
    subtotal: reqNumber(raw, "subtotal", "order"),
    delivery_fee: reqNumber(raw, "delivery_fee", "order"),
    tax: reqNumber(raw, "tax", "order"),
    total_amount: reqNumber(raw, "total_amount", "order"),
    eta_minutes: typeof raw.eta_minutes === "number" ? raw.eta_minutes : 0,
    payment_method: typeof raw.payment_method === "string" ? raw.payment_method : "COD",
    cancelled_reason: optString(raw, "cancelled_reason"),
    placed_at: optString(raw, "placed_at"),
    timeline,
    history_sync_warning:
      typeof raw.history_sync_warning === "string" ? raw.history_sync_warning : undefined,
  };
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
  getCart: async () => validateCartView(await request<unknown>("/api/v1/cart")),
  addToCart: async (payload: {
    dish_id: string;
    quantity: number;
    mode?: "add" | "set";
    clear_if_different_restaurant?: boolean;
  }) =>
    validateCartView(
      await request<unknown>("/api/v1/cart/items", {
        method: "POST",
        body: JSON.stringify(payload),
      })
    ),
  updateCartItem: async (dishId: string, quantity: number) =>
    validateCartView(
      await request<unknown>(`/api/v1/cart/items/${dishId}`, {
        method: "PATCH",
        body: JSON.stringify({ quantity }),
      })
    ),
  removeCartItem: async (dishId: string) =>
    validateCartView(
      await request<unknown>(`/api/v1/cart/items/${dishId}`, { method: "DELETE" })
    ),
  clearCart: async () =>
    validateCartView(await request<unknown>("/api/v1/cart", { method: "DELETE" })),

  // Orders
  previewOrder: async (addressId?: string | null) =>
    validateOrderPreview(
      await request<unknown>("/api/v1/orders/preview", {
        method: "POST",
        body: JSON.stringify(addressId ? { address_id: addressId } : {}),
      })
    ),
  placeOrder: async (payload: {
    confirmation_id: string;
    high_value_confirmed: boolean;
    payment_method?: "COD";
  }) =>
    validateOrderSummary(
      await request<unknown>("/api/v1/orders", {
        method: "POST",
        body: JSON.stringify({ ...payload, payment_method: "COD" }),
      })
    ),
  listOrders: async () => {
    const raw = await request<unknown>("/api/v1/orders");
    if (!Array.isArray(raw)) mismatch("orders", "expected array");
    return raw.map(validateOrderSummary);
  },
  trackOrder: async (orderRef: string) =>
    validateOrderSummary(
      await request<unknown>(`/api/v1/orders/${encodeURIComponent(orderRef)}`)
    ),
  cancelOrder: async (orderRef: string, reason?: string) =>
    validateOrderSummary(
      await request<unknown>(`/api/v1/orders/${encodeURIComponent(orderRef)}/cancel`, {
        method: "POST",
        body: JSON.stringify(reason ? { reason } : {}),
      })
    ),

  // Chat & Conversations
  listConversations: () => request<ConversationSummary[]>("/api/v1/conversations"),
  createConversation: (title?: string) =>
    request<ConversationSummary>("/api/v1/conversations", {
      method: "POST",
      body: JSON.stringify(title ? { title } : {}),
    }),
  getConversation: (conversationId: string) =>
    request<ConversationDetail>(`/api/v1/conversations/${conversationId}`),
  sendChat: async (payload: { message: string; conversation_id?: string | null }) => {
    const data = await request<ChatTurnResponse>("/api/v1/chat", {
      method: "POST",
      body: JSON.stringify(
        payload.conversation_id
          ? { message: payload.message, conversation_id: payload.conversation_id }
          : { message: payload.message }
      ),
    });
    return {
      ...data,
      pending_confirmation: data.pending_confirmation
        ? validateOrderPreview(data.pending_confirmation)
        : null,
      order: data.order ? validateOrderSummary(data.order) : null,
    };
  },
  streamChat: async (
    payload: { message: string; conversation_id?: string | null },
    handlers: {
      onMessageStart?: (event: StreamMessageStartEvent) => void;
      onStatus?: (event: StreamStatusEvent) => void;
      onToolStart?: (event: StreamToolStartEvent) => void;
      onToolResult?: (event: StreamToolResultEvent) => void;
      onTextDelta?: (event: StreamTextDeltaEvent) => void;
      onTerminalBuffered?: () => void;
    },
    options: { signal?: AbortSignal } = {}
  ): Promise<ChatTurnResponse> => {
    const response = await fetch("/api/v1/chat/stream", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
      },
      credentials: "include",
      signal: options.signal,
      body: JSON.stringify(
        payload.conversation_id
          ? { message: payload.message, conversation_id: payload.conversation_id }
          : { message: payload.message }
      ),
    });

    if (!response.ok) {
      let body: {
        error?: { code?: string; message?: string; details?: Record<string, unknown> };
      } | null = null;
      try {
        body = await response.json();
      } catch {
        body = null;
      }
      if (response.status === 401 && unauthorizedHandler) {
        unauthorizedHandler();
      }
      throw new ApiError(
        response.status,
        body?.error?.code ?? "HTTP_ERROR",
        body?.error?.message ?? `Request failed (${response.status}).`,
        body?.error?.details ?? {}
      );
    }

    if (!response.body) {
      throw new ApiError(
        502,
        "STREAM_UNAVAILABLE",
        "Streaming response body is not available."
      );
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    let lastEventId = 0;
    let lastTextSeq = -1;
    let bufferedComplete: ChatTurnResponse | null = null;
    let bufferedError: StreamErrorEvent | null = null;

    const processBlock = (rawBlock: string) => {
      if (!rawBlock.trim()) return;
      let eventId: number | null = null;
      let eventType = "";
      const dataLines: string[] = [];
      for (const line of rawBlock.split("\n")) {
        if (line.startsWith("id: ")) {
          const parsed = Number(line.slice(4).trim());
          if (Number.isInteger(parsed)) eventId = parsed;
        } else if (line.startsWith("event: ")) {
          eventType = line.slice(7).trim();
        } else if (line.startsWith("data: ")) {
          dataLines.push(line.slice(6));
        }
      }
      if (!eventType || dataLines.length === 0) return;
      if (eventId !== null) {
        if (eventId <= lastEventId) return;
        lastEventId = eventId;
      }
      // Do not process events after a terminal frame has been buffered.
      if (bufferedComplete || bufferedError) return;

      const parsedData = JSON.parse(dataLines.join("\n")) as unknown;
      if (eventType === "message_start") {
        handlers.onMessageStart?.(parsedData as StreamMessageStartEvent);
      } else if (eventType === "status") {
        handlers.onStatus?.(parsedData as StreamStatusEvent);
      } else if (eventType === "tool_start") {
        handlers.onToolStart?.(parsedData as StreamToolStartEvent);
      } else if (eventType === "tool_result") {
        handlers.onToolResult?.(parsedData as StreamToolResultEvent);
      } else if (eventType === "text_delta") {
        const td = parsedData as StreamTextDeltaEvent;
        if (typeof td.seq === "number" && td.seq <= lastTextSeq) return;
        if (typeof td.seq === "number") lastTextSeq = td.seq;
        handlers.onTextDelta?.(td);
      } else if (eventType === "message_complete") {
        const rawTurn = parsedData as ChatTurnResponse;
        bufferedComplete = {
          ...rawTurn,
          pending_confirmation: rawTurn.pending_confirmation
            ? validateOrderPreview(rawTurn.pending_confirmation)
            : null,
          order: rawTurn.order ? validateOrderSummary(rawTurn.order) : null,
        };
        // Keep consuming until reader.read() returns done === true before finalizing!
        handlers.onTerminalBuffered?.();
      } else if (eventType === "error") {
        bufferedError = parsedData as StreamErrorEvent;
        handlers.onTerminalBuffered?.();
      }
    };

    try {
      while (true) {
        const { value, done } = await reader.read();
        if (value) {
          buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
          let splitIdx = buffer.indexOf("\n\n");
          while (splitIdx !== -1) {
            const block = buffer.slice(0, splitIdx);
            buffer = buffer.slice(splitIdx + 2);
            processBlock(block);
            splitIdx = buffer.indexOf("\n\n");
          }
        }
        if (done) {
          buffer += decoder.decode().replace(/\r\n/g, "\n");
          if (buffer.trim()) {
            for (const tail of buffer.split("\n\n")) {
              processBlock(tail);
            }
          }
          break;
        }
      }
    } finally {
      reader.releaseLock();
    }

    const finalError = bufferedError as StreamErrorEvent | null;
    if (finalError) {
      throw new ApiError(
        500,
        finalError.code || "STREAM_ERROR",
        finalError.message || "Streaming chat failed."
      );
    }
    const finalComplete = bufferedComplete as ChatTurnResponse | null;
    if (!finalComplete) {
      throw new ApiError(
        502,
        "STREAM_INTERRUPTED",
        "Response stream ended unexpectedly before completion."
      );
    }
    return finalComplete;
  },
  confirmChatOrder: async (payload: {
    confirmation_id: string;
    conversation_id?: string | null;
    high_value_confirmed: boolean;
  }) =>
    validateOrderSummary(
      await request<unknown>("/api/v1/chat/confirm", {
        method: "POST",
        body: JSON.stringify({
          confirmation_id: payload.confirmation_id,
          conversation_id: payload.conversation_id ?? undefined,
          high_value_confirmed: payload.high_value_confirmed,
          payment_method: "COD",
        }),
      })
    ),
};
