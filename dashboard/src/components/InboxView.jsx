import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Bot,
  MessageSquare,
  Search,
  Send,
  User,
  UserCheck,
} from "lucide-react";

function formatTime(iso) {
  if (!iso) return "";
  try {
    return new Intl.DateTimeFormat("en-PK", {
      timeZone: "Asia/Karachi",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }).format(new Date(iso));
  } catch {
    return iso;
  }
}

function StatusBadge({ conv }) {
  if (conv.status === "needs_human") {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium bg-amber-100 text-amber-800 border border-amber-200">
        <AlertTriangle className="h-3 w-3" />
        Needs Human
      </span>
    );
  }
  if (conv.ai_enabled) {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium bg-emerald-100 text-emerald-800 border border-emerald-200">
        <Bot className="h-3 w-3" />
        AI Active
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium bg-slate-100 text-slate-700 border border-slate-200">
      <UserCheck className="h-3 w-3" />
      AI Paused
    </span>
  );
}

export default function InboxView({
  conversations,
  statusFilter,
  onStatusFilterChange,
  selectedId,
  onSelectConversation,
  activeThread,
  loadingThread,
  onToggleAI,
  onSendReply,
}) {
  const [search, setSearch] = useState("");
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [toggling, setToggling] = useState(false);
  const [error, setError] = useState("");
  const messagesEndRef = useRef(null);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [activeThread?.messages?.length, selectedId]);

  const filtered = conversations.filter((c) => {
    const q = search.trim().toLowerCase();
    if (!q) return true;
    return (
      (c.customer_name || "").toLowerCase().includes(q) ||
      (c.wa_id || "").toLowerCase().includes(q) ||
      (c.last_message_preview || "").toLowerCase().includes(q)
    );
  });

  const activeConv = activeThread?.conversation;

  const handleToggle = async () => {
    if (!activeConv || toggling) return;
    setToggling(true);
    setError("");
    try {
      await onToggleAI(activeConv.id, !activeConv.ai_enabled);
    } catch (err) {
      setError(err.message || "Failed to update AI setting");
    } finally {
      setToggling(false);
    }
  };

  const handleSend = async (e) => {
    e.preventDefault();
    const clean = draft.trim();
    if (!activeConv || !clean || sending) return;
    setSending(true);
    setError("");
    try {
      await onSendReply(activeConv.id, clean);
      setDraft("");
    } catch (err) {
      setError(err.message || "Failed to send WhatsApp reply");
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 h-[calc(100vh-8.5rem)] min-h-[540px]">
      {/* Left Sidebar: Conversations List */}
      <aside className="lg:col-span-4 bg-white rounded-xl border border-slate-200 shadow-sm flex flex-col overflow-hidden">
        <div className="p-3 border-b border-slate-200 space-y-2.5">
          <div className="relative">
            <Search className="h-4 w-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search patient name or WhatsApp..."
              aria-label="Search conversations"
              className="w-full pl-9 pr-3 py-2 text-sm rounded-lg border border-slate-200 focus:outline-none focus:ring-2 focus:ring-clinic-600"
            />
          </div>

          <div className="flex gap-1.5" role="tablist" aria-label="Filter conversations">
            {[
              { id: "all", label: "All" },
              { id: "needs_human", label: "Needs Human" },
              { id: "active", label: "Active" },
            ].map((tab) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={statusFilter === tab.id}
                onClick={() => onStatusFilterChange(tab.id)}
                className={`flex-1 py-1.5 px-2.5 rounded-lg text-xs font-medium transition-colors ${
                  statusFilter === tab.id
                    ? "bg-clinic-600 text-white"
                    : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex-1 overflow-y-auto divide-y divide-slate-100">
          {filtered.length === 0 ? (
            <div className="p-8 text-center text-sm text-slate-500">
              No conversations match this filter.
            </div>
          ) : (
            filtered.map((conv) => {
              const isSelected = conv.id === selectedId;
              return (
                <button
                  key={conv.id}
                  type="button"
                  onClick={() => onSelectConversation(conv.id)}
                  className={`w-full text-left p-3.5 transition-colors hover:bg-slate-50 ${
                    isSelected ? "bg-sky-50/80 border-l-4 border-l-clinic-600" : ""
                  }`}
                >
                  <div className="flex items-start justify-between gap-2 mb-1">
                    <span className="font-semibold text-sm text-slate-900 truncate">
                      {conv.customer_name || conv.wa_id}
                    </span>
                    <span className="text-[11px] text-slate-400 whitespace-nowrap">
                      {formatTime(conv.last_message_at)}
                    </span>
                  </div>
                  <p className="text-xs text-slate-600 truncate mb-2">
                    {conv.last_message_preview || "No messages yet"}
                  </p>
                  <div className="flex items-center justify-between gap-2">
                    <StatusBadge conv={conv} />
                    <span className="text-[11px] text-slate-400">+{conv.wa_id}</span>
                  </div>
                </button>
              );
            })
          )}
        </div>
      </aside>

      {/* Right Pane: Active Thread */}
      <section className="lg:col-span-8 bg-white rounded-xl border border-slate-200 shadow-sm flex flex-col overflow-hidden">
        {!activeConv ? (
          <div className="flex-1 flex flex-col items-center justify-center text-slate-400 p-8">
            <MessageSquare className="h-10 w-10 mb-2 opacity-60" />
            <p className="text-sm font-medium text-slate-600">
              Select a patient conversation to view history and reply
            </p>
          </div>
        ) : (
          <>
            {/* Thread Header */}
            <header className="px-4 py-3 border-b border-slate-200 flex flex-wrap items-center justify-between gap-3 bg-slate-50/60">
              <div>
                <div className="flex items-center gap-2">
                  <h2 className="font-semibold text-slate-900">
                    {activeConv.customer_name || activeConv.wa_id}
                  </h2>
                  <StatusBadge conv={activeConv} />
                </div>
                <p className="text-xs text-slate-500">
                  WhatsApp: +{activeConv.wa_id}
                  {activeConv.customer_email ? ` • ${activeConv.customer_email}` : ""}
                </p>
              </div>

              <div className="flex items-center gap-3">
                <span className="text-xs font-medium text-slate-700" id="ai-toggle-label">
                  AI Auto-Reply
                </span>
                <button
                  type="button"
                  role="switch"
                  aria-checked={activeConv.ai_enabled}
                  aria-labelledby="ai-toggle-label"
                  disabled={toggling}
                  onClick={handleToggle}
                  className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors focus:outline-none focus:ring-2 focus:ring-clinic-600 focus:ring-offset-2 disabled:opacity-50 ${
                    activeConv.ai_enabled ? "bg-emerald-600" : "bg-slate-300"
                  }`}
                >
                  <span
                    className={`pointer-events-none inline-block h-5 w-5 transform rounded-full bg-white shadow transition ${
                      activeConv.ai_enabled ? "translate-x-5" : "translate-x-0"
                    }`}
                  />
                </button>
              </div>
            </header>

            {/* Handoff Banner */}
            {activeConv.status === "needs_human" && (
              <div className="px-4 py-2.5 bg-amber-50 border-b border-amber-200 flex items-center gap-2 text-xs text-amber-900">
                <AlertTriangle className="h-4 w-4 text-amber-600 shrink-0" />
                <span>
                  <strong>Human Takeover Requested:</strong>{" "}
                  {activeConv.handoff_reason || "Patient requested clinic staff assistance."}
                </span>
              </div>
            )}

            {/* Message History */}
            <div className="flex-1 overflow-y-auto p-4 space-y-3 bg-slate-50/40">
              {loadingThread ? (
                <p className="text-center text-sm text-slate-400 py-8">Loading messages...</p>
              ) : (
                activeThread.messages.map((msg) => {
                  const isUser = msg.role === "user";
                  const isHumanStaff = msg.role === "human_agent";
                  return (
                    <div
                      key={msg.id}
                      className={`flex ${isUser ? "justify-start" : "justify-end"}`}
                    >
                      <div
                        className={`max-w-[78%] rounded-2xl px-4 py-2.5 shadow-sm text-sm ${
                          isUser
                            ? "bg-white border border-slate-200 text-slate-900 rounded-bl-sm"
                            : isHumanStaff
                            ? "bg-clinic-700 text-white rounded-br-sm"
                            : "bg-sky-100 text-slate-900 border border-sky-200 rounded-br-sm"
                        }`}
                      >
                        <div className="flex items-center gap-1.5 mb-1 text-[11px] opacity-80">
                          {isUser ? (
                            <>
                              <User className="h-3 w-3" />
                              <span>Patient</span>
                            </>
                          ) : isHumanStaff ? (
                            <>
                              <UserCheck className="h-3 w-3" />
                              <span>Clinic Staff</span>
                            </>
                          ) : (
                            <>
                              <Bot className="h-3 w-3" />
                              <span>AI Assistant</span>
                            </>
                          )}
                          <span>•</span>
                          <span>{formatTime(msg.created_at)}</span>
                        </div>
                        <p className="whitespace-pre-wrap break-words leading-relaxed">
                          {msg.content}
                        </p>
                      </div>
                    </div>
                  );
                })
              )}
              <div ref={messagesEndRef} />
            </div>

            {/* Reply Composer */}
            <footer className="p-3 border-t border-slate-200 bg-white space-y-2">
              {error && (
                <div
                  role="alert"
                  className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-1.5"
                >
                  {error}
                </div>
              )}
              <form onSubmit={handleSend} className="flex gap-2">
                <input
                  type="text"
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  placeholder="Type a WhatsApp reply as clinic staff (sending pauses AI)..."
                  aria-label="Reply message"
                  className="flex-1 px-3.5 py-2.5 text-sm rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-clinic-600"
                />
                <button
                  type="submit"
                  disabled={sending || !draft.trim()}
                  className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-lg bg-clinic-600 hover:bg-clinic-700 disabled:opacity-50 text-white text-sm font-medium transition-colors"
                >
                  <Send className="h-4 w-4" />
                  {sending ? "Sending..." : "Send"}
                </button>
              </form>
            </footer>
          </>
        )}
      </section>
    </div>
  );
}
