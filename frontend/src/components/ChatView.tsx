import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, api } from "../api/client";
import type {
  CartView,
  ChatMessage,
  ConversationSummary,
  LiveToolCall,
  OrderPreview,
  OrderSummary,
} from "../types";
import { ConfirmationCard } from "./ConfirmationCard";
import { LiveCartPanel } from "./LiveCartPanel";

interface Props {
  cart: CartView | null;
  cartLoading: boolean;
  cartError: string | null;
  manualCartSeq: number;
  onCartChanged: () => Promise<void>;
  onCartUpdated: (nextCart: CartView) => void;
  onOrderPlaced: (order: OrderSummary) => Promise<void>;
  onOpenCartTab: () => void;
}

const MUTATING_CART_TOOLS = new Set([
  "add_to_cart",
  "swap_cart_item",
  "place_order",
  "cancel_order",
]);

const SAMPLE_PROMPTS = [
  "Find vegetarian restaurants in Bengaluru",
  "Show menu for R001",
  "Order something spicy under 300 in 30 minutes, no peanuts",
  "Make it two",
];

export function ChatView({
  cart,
  cartLoading,
  cartError,
  manualCartSeq,
  onCartChanged,
  onCartUpdated,
  onOrderPlaced,
  onOpenCartTab,
}: Props) {
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [loadingList, setLoadingList] = useState(true);
  const [loadingConv, setLoadingConv] = useState(false);
  const [sending, setSending] = useState(false);
  const [finalizing, setFinalizing] = useState(false);
  const [streamStatus, setStreamStatus] = useState<string | null>(null);
  const [streamText, setStreamText] = useState("");
  const [liveTools, setLiveTools] = useState<LiveToolCall[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [pendingPreview, setPendingPreview] = useState<OrderPreview | null>(null);
  const [previewNotice, setPreviewNotice] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [confirmError, setConfirmError] = useState<string | null>(null);
  const [mobileCartOpen, setMobileCartOpen] = useState(false);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const streamConvIdRef = useRef<string | null>(null);
  const streamGenRef = useRef(0);
  const lastManualCartSeqRef = useRef(manualCartSeq);

  const cancelActiveStream = () => {
    streamGenRef.current += 1;
    const activeController = abortRef.current;
    abortRef.current = null;
    streamConvIdRef.current = null;
    activeController?.abort();
    setSending(false);
    setFinalizing(false);
    setStreamStatus(null);
    setStreamText("");
    setLiveTools([]);
  };

  const loadConversations = async () => {
    setLoadingList(true);
    try {
      const list = await api.listConversations();
      setConversations(list);
      if (list.length > 0 && !activeConvId) {
        await openConversation(list[0].id);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load conversations.");
    } finally {
      setLoadingList(false);
    }
  };

  const openConversation = async (id: string) => {
    const wasStreaming = abortRef.current !== null;
    if (wasStreaming) {
      cancelActiveStream();
    }
    const navGen = ++streamGenRef.current;
    setLoadingConv(true);
    setError(null);
    setPendingPreview(null);
    setPreviewNotice(null);
    setConfirmError(null);
    try {
      const detail = await api.getConversation(id);
      if (streamGenRef.current !== navGen) return;
      setActiveConvId(detail.id);
      setMessages(detail.messages);
      if (wasStreaming) {
        try {
          const list = await api.listConversations();
          if (streamGenRef.current === navGen) {
            setConversations(list);
          }
        } catch {
          // Keep existing sidebar state on reconciliation failure.
        }
        await onCartChanged();
      }
    } catch (err) {
      if (streamGenRef.current !== navGen) return;
      setError(err instanceof ApiError ? err.message : "Could not load conversation.");
    } finally {
      if (streamGenRef.current === navGen) {
        setLoadingConv(false);
      }
    }
  };

  useEffect(() => {
    void loadConversations();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, pendingPreview, sending, streamText, liveTools]);

  useEffect(() => {
    if (manualCartSeq === lastManualCartSeqRef.current) return;
    lastManualCartSeqRef.current = manualCartSeq;
    if (pendingPreview !== null) {
      setPendingPreview(null);
      setConfirmError(null);
      setPreviewNotice(
        "Cart updated — previous order preview was invalidated. Request a new preview before ordering."
      );
    }
  }, [manualCartSeq, pendingPreview]);

  useEffect(() => {
    return () => {
      streamGenRef.current += 1;
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, []);

  const handleNewChat = async () => {
    const wasStreaming = abortRef.current !== null;
    if (wasStreaming) {
      cancelActiveStream();
    }
    const navGen = ++streamGenRef.current;
    setLoadingConv(false);
    setError(null);
    setPendingPreview(null);
    setPreviewNotice(null);
    setConfirmError(null);
    try {
      const created = await api.createConversation("New conversation");
      if (streamGenRef.current !== navGen) return;
      setActiveConvId(created.id);
      setMessages([]);
      setConversations((prev) => [
        {
          id: created.id,
          title: created.title,
          created_at: created.created_at,
          updated_at: created.created_at,
        },
        ...prev,
      ]);
      if (wasStreaming) {
        try {
          const list = await api.listConversations();
          if (streamGenRef.current === navGen) {
            setConversations(list);
          }
        } catch {
          // Keep optimistic sidebar list on reconciliation failure.
        }
        await onCartChanged();
      }
    } catch (err) {
      if (streamGenRef.current !== navGen) return;
      setError(err instanceof ApiError ? err.message : "Could not create conversation.");
    }
  };

  const handleStop = () => {
    abortRef.current?.abort();
  };

  const handleSend = async (e?: FormEvent, overrideText?: string) => {
    e?.preventDefault();
    const text = (overrideText ?? input).trim();
    if (!text || sending) return;
    setError(null);
    setPreviewNotice(null);
    setConfirmError(null);
    setSending(true);
    setFinalizing(false);
    setStreamStatus("Starting request…");
    setStreamText("");
    setLiveTools([]);
    streamConvIdRef.current = activeConvId;
    if (!overrideText) setInput("");

    const controller = new AbortController();
    const reqGen = ++streamGenRef.current;
    const isCurrent = () => streamGenRef.current === reqGen;
    abortRef.current = controller;

    const tempId = `tmp-${Date.now()}`;
    setMessages((prev) => [
      ...prev,
      { id: tempId, role: "user", content: text },
    ]);

    let partialText = "";
    let partialTools: LiveToolCall[] = [];
    let resolvedConvId: string | null = activeConvId;

    try {
      // Strictly wait for stream EOF (done: true) before unlocking controls or applying final DTO.
      const turn = await api.streamChat(
        {
          message: text,
          conversation_id: activeConvId,
        },
        {
          onMessageStart: (evt) => {
            if (!isCurrent()) return;
            resolvedConvId = evt.conversation_id;
            streamConvIdRef.current = evt.conversation_id;
            setActiveConvId(evt.conversation_id);
            setMessages((prev) =>
              prev.map((m) =>
                m.id === tempId ? { ...m, id: evt.user_message_id } : m
              )
            );
          },
          onStatus: (evt) => {
            if (!isCurrent()) return;
            setStreamStatus(evt.label);
          },
          onToolStart: (evt) => {
            if (!isCurrent()) return;
            const next: LiveToolCall = {
              call_index: evt.call_index,
              tool_name: evt.tool_name,
              arguments: evt.arguments,
              read_only: evt.read_only,
              status: "running",
            };
            partialTools = [...partialTools, next];
            setLiveTools(partialTools);
          },
          onToolResult: (evt) => {
            if (!isCurrent()) return;
            partialTools = partialTools.map((tc) =>
              tc.call_index === evt.call_index
                ? {
                    ...tc,
                    status: evt.ok ? "ok" : "error",
                    error_code: evt.error_code,
                    summary: evt.summary,
                  }
                : tc
            );
            setLiveTools(partialTools);
            if (evt.ok && MUTATING_CART_TOOLS.has(evt.tool_name)) {
              void onCartChanged();
            }
          },
          onTextDelta: (evt) => {
            if (!isCurrent()) return;
            partialText += evt.delta;
            setStreamText(partialText);
          },
          onTerminalBuffered: () => {
            if (!isCurrent()) return;
            // Keep input & confirmation controls locked until stream EOF (done: true)!
            setFinalizing(true);
            setStreamStatus("Finalizing turn…");
          },
        },
        { signal: controller.signal }
      );

      if (!isCurrent()) return;

      const finalizedId = turn.message_id ?? `asst-${Date.now()}`;
      setActiveConvId(turn.conversation_id);
      setPendingPreview(turn.pending_confirmation ?? null);
      setStreamStatus(null);
      setStreamText("");
      setLiveTools([]);
      setFinalizing(false);

      // Atomically swap the temporary streaming bubble for the finalized assistant message.
      setMessages((prev) =>
        prev.some((m) => m.id === finalizedId)
          ? prev
          : [
              ...prev,
              {
                id: finalizedId,
                role: "assistant",
                content: turn.response,
                extracted_intent: turn.extracted_intent,
                mcp_calls: turn.mcp_calls,
                metadata: {
                  action_kind: turn.action_kind,
                  reason_code: turn.reason_code,
                },
              },
            ]
      );

      const mutating = turn.mcp_calls.some((c) =>
        MUTATING_CART_TOOLS.has(c.tool_name)
      );
      if (mutating) {
        await onCartChanged();
      }
      if (!isCurrent()) return;
      if (turn.order) {
        await onOrderPlaced(turn.order);
        if (!isCurrent()) return;
        setPendingPreview(null);
      }

      const list = await api.listConversations();
      if (!isCurrent()) return;
      setConversations(list);
    } catch (err) {
      if (!isCurrent()) return;
      const isAbort = err instanceof DOMException && err.name === "AbortError";
      const notice = isAbort
        ? "Response stopped before completion. Any already-dispatched cart or order action may still have completed; cart and conversation state have been reconciled."
        : err instanceof ApiError
          ? err.message
          : "Chat stream failed before completion. Check backend/LLM availability.";
      setError(notice);
      setStreamStatus(null);
      setStreamText("");
      setLiveTools([]);
      setFinalizing(false);

      // Never render an interrupted turn as successfully completed and never auto-retry!
      setMessages((prev) => [
        ...prev,
        {
          id: `interrupted-${Date.now()}`,
          role: "assistant",
          content: partialText
            ? `${partialText}\n\n[Interrupted before completion]`
            : isAbort
              ? "[Stopped before completion]"
              : "[Response interrupted before completion]",
          metadata: {
            action_kind: "interrupted",
            reason_code: isAbort
              ? "CLIENT_ABORTED"
              : err instanceof ApiError
                ? err.code
                : "STREAM_INTERRUPTED",
          },
        },
      ]);

      // Reconcile cart and conversation metadata safely after interruption.
      await onCartChanged();
      if (!isCurrent()) return;
      const targetConvId = resolvedConvId ?? streamConvIdRef.current;
      if (targetConvId) {
        try {
          const list = await api.listConversations();
          if (isCurrent()) {
            setConversations(list);
          }
        } catch {
          // Keep existing sidebar state on reconciliation failure.
        }
      }
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
      }
      if (isCurrent()) {
        setSending(false);
        setFinalizing(false);
        setStreamStatus(null);
        setStreamText("");
        setLiveTools([]);
      }
    }
  };

  const handleConfirmPreview = async (highValueConfirmed: boolean) => {
    if (!pendingPreview) return;
    setConfirming(true);
    setConfirmError(null);
    try {
      const order = await api.confirmChatOrder({
        confirmation_id: pendingPreview.confirmation_id,
        conversation_id: activeConvId,
        high_value_confirmed: highValueConfirmed,
      });
      setPendingPreview(null);
      await onOrderPlaced(order);
      if (activeConvId) {
        const detail = await api.getConversation(activeConvId);
        setMessages(detail.messages);
      }
      if (order.history_sync_warning) {
        setError(order.history_sync_warning);
      }
    } catch (err) {
      setConfirmError(
        err instanceof ApiError ? err.message : "Order confirmation failed."
      );
    } finally {
      setConfirming(false);
    }
  };

  const chatBusy = sending || confirming;
  const cartCount = cart?.item_count ?? 0;

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-[220px_minmax(0,1fr)] xl:grid-cols-[220px_minmax(0,1fr)_310px]">
      {/* Persistent Conversations Sidebar */}
      <aside className="flex min-w-0 flex-col rounded-xl border border-stone-200 bg-white p-3">
        <button
          type="button"
          onClick={handleNewChat}
          className="mb-3 w-full rounded-lg bg-orange-500 px-3 py-2 text-sm font-semibold text-white hover:bg-orange-600"
        >
          + New Chat
        </button>
        <div className="flex-1 space-y-1 overflow-y-auto max-h-[60vh]">
          {loadingList && (
            <p className="px-2 py-1 text-xs text-stone-400">Loading chats…</p>
          )}
          {!loadingList && conversations.length === 0 && (
            <p className="px-2 py-1 text-xs text-stone-400">
              No saved conversations yet.
            </p>
          )}
          {conversations.map((c) => (
            <button
              key={c.id}
              type="button"
              onClick={() => void openConversation(c.id)}
              className={`w-full truncate rounded-lg px-2.5 py-2 text-left text-xs font-medium transition ${
                c.id === activeConvId
                  ? "bg-orange-50 text-orange-800 ring-1 ring-orange-200"
                  : "text-stone-600 hover:bg-stone-100"
              }`}
              title={c.title}
            >
              {c.title}
            </button>
          ))}
        </div>
      </aside>

      {/* Main Chat Column (includes collapsible cart bar/drawer below xl) */}
      <div className="flex min-w-0 flex-col gap-3">
        {/* Below xl: non-obstructing collapsible cart bar & inline drawer */}
        <div className="xl:hidden">
          <button
            type="button"
            aria-expanded={mobileCartOpen}
            onClick={() => setMobileCartOpen((open) => !open)}
            className="flex w-full items-center justify-between gap-2 rounded-xl border border-stone-200 bg-white px-3.5 py-2.5 text-left text-xs shadow-xs hover:bg-stone-50"
          >
            <div className="flex min-w-0 flex-1 items-center gap-2">
              <span className="shrink-0 font-bold text-stone-900">
                Cart{cartCount > 0 ? ` (${cartCount})` : ""}
              </span>
              {cartError && (
                <span
                  className="h-2 w-2 shrink-0 rounded-full bg-amber-500"
                  title="Cart refresh failed; showing last synced state"
                />
              )}
              {cart && cart.items.length > 0 ? (
                <span className="truncate text-stone-500">
                  {cart.restaurant_name ?? "Active cart"}
                </span>
              ) : (
                <span className="truncate text-stone-400">Empty</span>
              )}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              {cart && cart.items.length > 0 && (
                <span className="whitespace-nowrap font-semibold text-stone-900 tabular-nums">
                  ₹{cart.estimated_total}
                </span>
              )}
              <span className="font-semibold text-orange-600">
                {mobileCartOpen ? "Hide" : "View"}
              </span>
            </div>
          </button>
          {mobileCartOpen && (
            <div className="mt-2">
              <LiveCartPanel
                cart={cart}
                loading={cartLoading}
                error={cartError}
                chatBusy={chatBusy}
                onRetry={onCartChanged}
                onCartUpdated={onCartUpdated}
                onOpenCartTab={onOpenCartTab}
              />
            </div>
          )}
        </div>

        {/* Main Chat Panel */}
        <section className="flex min-w-0 min-h-[70vh] flex-col rounded-xl border border-stone-200 bg-white shadow-sm">
        <div className="flex-1 space-y-3 overflow-y-auto p-4 max-h-[62vh]">
          {loadingConv && (
            <p className="text-center text-sm text-stone-400">
              Loading conversation history…
            </p>
          )}
          {!loadingConv && messages.length === 0 && (
            <div className="py-10 text-center">
              <p className="text-base font-semibold text-stone-800">
                Ask Twiggy Genie
              </p>
              <p className="mt-1 text-sm text-stone-500">
                Every request passes structured JSON extraction, deterministic
                safety validation, and authenticated MCP tools.
              </p>
              <div className="mt-5 flex flex-wrap justify-center gap-2">
                {SAMPLE_PROMPTS.map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    onClick={() => void handleSend(undefined, prompt)}
                    className="rounded-full border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs text-stone-700 hover:border-orange-300 hover:bg-orange-50"
                  >
                    {prompt}
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((m) => (
            <div
              key={m.id}
              className={`flex ${m.role === "user" ? "justify-end" : "justify-start"}`}
            >
              <div
                className={`max-w-[85%] rounded-2xl px-4 py-2.5 text-sm shadow-xs ${
                  m.role === "user"
                    ? "bg-orange-500 text-white"
                    : m.metadata?.action_kind === "clarify"
                      ? "border border-sky-200 bg-sky-50 text-stone-900"
                      : m.metadata?.action_kind === "refuse" || m.metadata?.action_kind === "interrupted"
                        ? "border border-red-200 bg-red-50 text-stone-900"
                        : "border border-stone-200 bg-stone-50 text-stone-900"
                }`}
              >
                {m.role === "assistant" && m.metadata?.action_kind && (
                  <div className="mb-1 flex flex-wrap items-center gap-1.5">
                    <span className="rounded bg-white/80 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-stone-600 ring-1 ring-stone-200">
                      {m.metadata.action_kind}
                    </span>
                    {m.metadata.reason_code && (
                      <span className="text-[10px] text-stone-500">
                        {m.metadata.reason_code}
                      </span>
                    )}
                  </div>
                )}

                <p className="whitespace-pre-wrap leading-relaxed">{m.content}</p>

                {m.role === "assistant" &&
                  ((m.mcp_calls && m.mcp_calls.length > 0) || m.extracted_intent) && (
                    <details className="mt-2 rounded-lg border border-stone-200 bg-white p-2 text-xs text-stone-600">
                      <summary className="cursor-pointer font-medium text-stone-700">
                        Trace: {m.mcp_calls?.length ?? 0} MCP call(s) & extracted intent
                      </summary>
                      {m.mcp_calls && m.mcp_calls.length > 0 && (
                        <div className="mt-2 flex flex-wrap gap-1">
                          {m.mcp_calls.map((call, idx) => (
                            <span
                              key={`${call.tool_name}-${idx}`}
                              className={`rounded px-1.5 py-0.5 font-mono text-[10px] ${
                                call.response?.ok
                                  ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                                  : "bg-red-50 text-red-700 ring-1 ring-red-200"
                              }`}
                            >
                              {call.tool_name}: {call.response?.ok ? "ok" : "error"}
                            </span>
                          ))}
                        </div>
                      )}
                      {m.extracted_intent && (
                        <pre className="mt-2 max-h-40 overflow-auto rounded bg-stone-900 p-2 text-[10px] text-stone-100">
                          {JSON.stringify(m.extracted_intent, null, 2)}
                        </pre>
                      )}
                    </details>
                  )}
              </div>
            </div>
          ))}

          {sending && (streamStatus !== null || streamText.length > 0 || liveTools.length > 0) && (
            <div className="flex justify-start">
              <div className="max-w-[85%] rounded-2xl border border-orange-200 bg-orange-50/40 px-4 py-2.5 text-sm text-stone-800 shadow-xs">
                <div className="mb-1 flex items-center gap-2 text-xs text-orange-700">
                  <span className="inline-block h-2 w-2 animate-pulse rounded-full bg-orange-500" />
                  <span>{streamStatus ?? "Thinking & validating via MCP…"}</span>
                </div>
                {liveTools.length > 0 && (
                  <div className="mb-2 flex flex-wrap gap-1.5">
                    {liveTools.map((tc) => (
                      <span
                        key={`${tc.tool_name}-${tc.call_index}`}
                        className={`rounded px-2 py-0.5 font-mono text-[10px] ${
                          tc.status === "running"
                            ? "animate-pulse bg-amber-100 text-amber-800 ring-1 ring-amber-300"
                            : tc.status === "ok"
                              ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                              : "bg-red-50 text-red-700 ring-1 ring-red-200"
                        }`}
                      >
                        {tc.tool_name}: {tc.status}
                        {tc.summary ? ` · ${tc.summary}` : ""}
                      </span>
                    ))}
                  </div>
                )}
                {streamText && (
                  <p className="whitespace-pre-wrap leading-relaxed text-stone-900">
                    {streamText}
                  </p>
                )}
                {finalizing && (
                  <p className="mt-1 text-[10px] text-stone-500">
                    Completing delivery verification…
                  </p>
                )}
              </div>
            </div>
          )}

          {pendingPreview && (
            <ConfirmationCard
              preview={pendingPreview}
              submitting={confirming || sending}
              error={confirmError}
              onConfirm={(hv) => void handleConfirmPreview(hv)}
              onDismiss={() => {
                setPendingPreview(null);
                setConfirmError(null);
              }}
            />
          )}

          <div ref={bottomRef} />
        </div>

        {previewNotice && (
          <div className="mx-4 mb-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
            {previewNotice}
          </div>
        )}

        {error && (
          <div className="mx-4 mb-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            {error}
          </div>
        )}

        <form
          onSubmit={(e) => void handleSend(e)}
          className="flex items-center gap-2 border-t border-stone-200 p-3"
        >
          <input
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            disabled={sending}
            placeholder="Ask for restaurants, menus, cart changes, preview, track or cancel…"
            className="flex-1 rounded-lg border border-stone-300 px-3.5 py-2 text-sm focus:border-orange-500 focus:outline-none disabled:bg-stone-100"
          />
          {sending ? (
            <button
              type="button"
              onClick={handleStop}
              disabled={finalizing}
              className="rounded-lg border border-red-300 bg-red-50 px-4 py-2 text-sm font-semibold text-red-700 hover:bg-red-100 disabled:opacity-50"
            >
              Stop
            </button>
          ) : (
            <button
              type="submit"
              disabled={!input.trim()}
              className="rounded-lg bg-orange-500 px-4 py-2 text-sm font-semibold text-white hover:bg-orange-600 disabled:opacity-50"
            >
              Send
            </button>
          )}
        </form>
      </section>
      </div>

      {/* Desktop (xl+): persistent right-side live cart panel */}
      <div className="hidden xl:block xl:min-w-0">
        <LiveCartPanel
          cart={cart}
          loading={cartLoading}
          error={cartError}
          chatBusy={chatBusy}
          onRetry={onCartChanged}
          onCartUpdated={onCartUpdated}
          onOpenCartTab={onOpenCartTab}
          className="xl:sticky xl:top-20"
        />
      </div>
    </div>
  );
}
