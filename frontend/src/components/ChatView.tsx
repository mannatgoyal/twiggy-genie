import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, api } from "../api/client";
import type {
  ChatMessage,
  ConversationSummary,
  OrderPreview,
  OrderSummary,
} from "../types";
import { ConfirmationCard } from "./ConfirmationCard";

interface Props {
  onCartChanged: () => Promise<void>;
  onOrderPlaced: (order: OrderSummary) => Promise<void>;
}

const SAMPLE_PROMPTS = [
  "Find vegetarian restaurants in Bengaluru",
  "Show menu for R001",
  "Order something spicy under 300 in 30 minutes, no peanuts",
  "Make it two",
];

export function ChatView({ onCartChanged, onOrderPlaced }: Props) {
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [loadingList, setLoadingList] = useState(true);
  const [loadingConv, setLoadingConv] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingPreview, setPendingPreview] = useState<OrderPreview | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [confirmError, setConfirmError] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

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
    setLoadingConv(true);
    setError(null);
    setPendingPreview(null);
    setConfirmError(null);
    try {
      const detail = await api.getConversation(id);
      setActiveConvId(detail.id);
      setMessages(detail.messages);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load conversation.");
    } finally {
      setLoadingConv(false);
    }
  };

  useEffect(() => {
    void loadConversations();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, pendingPreview, sending]);

  const handleNewChat = async () => {
    setError(null);
    setPendingPreview(null);
    setConfirmError(null);
    try {
      const created = await api.createConversation("New conversation");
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
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not create conversation.");
    }
  };

  const handleSend = async (e?: FormEvent, overrideText?: string) => {
    e?.preventDefault();
    const text = (overrideText ?? input).trim();
    if (!text || sending) return;
    setError(null);
    setConfirmError(null);
    setSending(true);
    if (!overrideText) setInput("");

    const tempId = `tmp-${Date.now()}`;
    setMessages((prev) => [
      ...prev,
      { id: tempId, role: "user", content: text },
    ]);

    try {
      const turn = await api.sendChat({
        message: text,
        conversation_id: activeConvId,
      });
      setActiveConvId(turn.conversation_id);
      setPendingPreview(turn.pending_confirmation ?? null);

      setMessages((prev) => [
        ...prev,
        {
          id: `asst-${Date.now()}`,
          role: "assistant",
          content: turn.response,
          extracted_intent: turn.extracted_intent,
          mcp_calls: turn.mcp_calls,
          metadata: {
            action_kind: turn.action_kind,
            reason_code: turn.reason_code,
          },
        },
      ]);

      const mutating = turn.mcp_calls.some(
        (c) =>
          c.tool_name === "add_to_cart" ||
          c.tool_name === "place_order" ||
          c.tool_name === "cancel_order"
      );
      if (mutating) {
        await onCartChanged();
      }
      if (turn.order) {
        await onOrderPlaced(turn.order);
        setPendingPreview(null);
      }

      const list = await api.listConversations();
      setConversations(list);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Chat request failed. Check backend/LLM availability."
      );
    } finally {
      setSending(false);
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

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-[240px_1fr]">
      {/* Persistent Conversations Sidebar */}
      <aside className="flex flex-col rounded-xl border border-stone-200 bg-white p-3">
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

      {/* Main Chat Panel */}
      <section className="flex min-h-[70vh] flex-col rounded-xl border border-stone-200 bg-white shadow-sm">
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
                      : m.metadata?.action_kind === "refuse"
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

          {sending && (
            <div className="flex justify-start">
              <div className="rounded-2xl border border-stone-200 bg-stone-50 px-4 py-2.5 text-sm text-stone-500">
                Thinking & validating via MCP…
              </div>
            </div>
          )}

          {pendingPreview && (
            <ConfirmationCard
              preview={pendingPreview}
              submitting={confirming}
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
          <button
            type="submit"
            disabled={sending || !input.trim()}
            className="rounded-lg bg-orange-500 px-4 py-2 text-sm font-semibold text-white hover:bg-orange-600 disabled:opacity-50"
          >
            Send
          </button>
        </form>
      </section>
    </div>
  );
}
