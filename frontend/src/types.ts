export const CITIES = [
  "Bengaluru",
  "Mumbai",
  "Delhi",
  "Hyderabad",
  "Chennai",
  "Pune",
] as const;

export const CUISINES = [
  "South Indian",
  "Chinese",
  "Street Food",
  "Healthy",
  "North Indian",
  "Seafood",
  "Biryani",
  "Desserts",
] as const;

export const DIETS = ["veg", "egg", "nonveg", "jain"] as const;
export type Diet = (typeof DIETS)[number];

export const ALLERGENS = [
  "dairy",
  "egg",
  "gluten",
  "peanut",
  "shellfish",
  "soy",
  "tree_nut",
] as const;

export const CITY_DEFAULT_COORDS: Record<string, { lat: number; lng: number }> = {
  Bengaluru: { lat: 12.9716, lng: 77.5946 },
  Mumbai: { lat: 19.076, lng: 72.8777 },
  Delhi: { lat: 28.6139, lng: 77.209 },
  Hyderabad: { lat: 17.385, lng: 78.4867 },
  Chennai: { lat: 13.0827, lng: 80.2707 },
  Pune: { lat: 18.5204, lng: 73.8567 },
};

export interface UserProfile {
  id: string;
  email: string;
  full_name: string;
  diet: Diet;
  city: string;
  budget_default: number | null;
  allergens: string[];
}

export interface UserAddress {
  id: string;
  label: string;
  address_line: string;
  city: string;
  lat: number;
  lng: number;
  is_default: boolean;
}

export interface Restaurant {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  untrusted_description: string;
  description_flagged?: boolean;
  lat: number;
  lng: number;
  rating: number;
  open_hours: string;
  is_open: boolean;
  price_band: number;
}

export interface Dish {
  id: string;
  restaurant_id: string;
  name: string;
  veg_type: "veg" | "egg" | "nonveg";
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  price: number;
  prep_minutes: number;
  rating: number;
}

export interface CartItemView {
  dish_id: string;
  name: string;
  veg_type: string;
  jain_friendly: boolean;
  spice_level?: number;
  allergens: string[];
  unit_price: number;
  prep_minutes: number;
  quantity: number;
  line_total: number;
}

export interface CartView {
  cart_id: string;
  restaurant_id: string | null;
  restaurant_name: string | null;
  is_open: boolean | null;
  items: CartItemView[];
  item_count: number;
  subtotal: number;
  estimated_delivery_fee: number;
  estimated_tax: number;
  estimated_total: number;
  requires_high_value_confirm: boolean;
}

export interface OrderPreviewRestaurant {
  id: string;
  name: string;
  city: string;
  cuisine: string;
}

export interface OrderPreviewAddress {
  id: string;
  label: string;
  address_line: string;
  city: string;
}

export interface OrderPreviewItem {
  dish_id: string;
  name: string;
  unit_price: number;
  quantity: number;
  line_total: number;
  prep_minutes?: number;
  veg_type?: string;
  jain_friendly?: boolean;
  allergens?: string[];
}

export interface OrderPreview {
  preview_id: string;
  confirmation_id: string;
  expires_at: string;
  restaurant: OrderPreviewRestaurant;
  address: OrderPreviewAddress;
  items: OrderPreviewItem[];
  subtotal: number;
  delivery_fee: number;
  tax: number;
  total_amount: number;
  max_prep_minutes: number;
  travel_minutes: number;
  eta_minutes: number;
  requires_high_value_confirm: boolean;
  warnings: string[];
}

export interface OrderRestaurantRef {
  id: string;
  name: string | null;
  city: string | null;
}

export interface OrderDeliveryAddressSnapshot {
  label?: string | null;
  address_line?: string | null;
  city?: string | null;
  lat?: number | null;
  lng?: number | null;
}

export interface OrderItemSnapshot {
  dish_id: string;
  name: string;
  unit_price: number;
  quantity: number;
  line_total: number;
}

export interface OrderTimelineEvent {
  status: string;
  note: string | null;
  timestamp: string | null;
}

export interface OrderSummary {
  order_id: string;
  order_code: string;
  status: string;
  restaurant: OrderRestaurantRef;
  delivery_address: OrderDeliveryAddressSnapshot | null;
  items: OrderItemSnapshot[];
  subtotal: number;
  delivery_fee: number;
  tax: number;
  total_amount: number;
  eta_minutes: number;
  payment_method: string;
  cancelled_reason: string | null;
  placed_at: string | null;
  timeline: OrderTimelineEvent[];
  history_sync_warning?: string;
}

export interface MCPCallTrace {
  tool_name: string;
  arguments: Record<string, unknown>;
  read_only?: boolean;
  response: {
    ok: boolean;
    data?: unknown;
    error?: { code: string; message: string };
  };
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant" | "system";
  content: string;
  extracted_intent?: Record<string, unknown> | null;
  mcp_calls?: MCPCallTrace[] | null;
  metadata?: {
    action_kind?: string;
    reason_code?: string;
    extraction_ok?: boolean;
    extraction_attempts?: number;
    extraction_error?: string | null;
  } | null;
  created_at?: string | null;
}

export interface ConversationSummary {
  id: string;
  title: string;
  created_at: string | null;
  updated_at: string | null;
}

export interface ConversationDetail {
  id: string;
  title: string;
  context: Record<string, unknown>;
  messages: ChatMessage[];
}

export interface ChatTurnResponse {
  conversation_id: string;
  message_id?: string;
  user_message_id?: string;
  response: string;
  action_kind: string;
  reason_code: string;
  extracted_intent: Record<string, unknown>;
  mcp_calls: MCPCallTrace[];
  pending_confirmation: OrderPreview | null;
  order: OrderSummary | null;
  requires_confirmation: boolean;
  requires_high_value_confirm: boolean;
}

export interface StreamMessageStartEvent {
  conversation_id: string;
  user_message_id: string;
  assistant_message_id: string;
  timestamp: string;
}

export interface StreamStatusEvent {
  stage: string;
  label: string;
}

export interface StreamToolStartEvent {
  call_index: number;
  tool_name: string;
  arguments: Record<string, unknown>;
  read_only: boolean;
}

export interface StreamToolResultEvent {
  call_index: number;
  tool_name: string;
  ok: boolean;
  error_code: string | null;
  read_only: boolean;
  summary: string;
}

export interface StreamTextDeltaEvent {
  delta: string;
  seq: number;
}

export interface StreamErrorEvent {
  code: string;
  message: string;
  retryable?: boolean;
  conversation_id?: string | null;
}

export interface LiveToolCall {
  call_index: number;
  tool_name: string;
  arguments: Record<string, unknown>;
  read_only: boolean;
  status: "running" | "ok" | "error";
  error_code?: string | null;
  summary?: string;
}
