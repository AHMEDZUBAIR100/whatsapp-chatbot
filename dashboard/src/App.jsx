import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  CalendarCheck,
  Eye,
  LogOut,
  MessageSquare,
} from "lucide-react";
import { api, ApiError, createDashboardSocket } from "./api";
import InboxView from "./components/InboxView";
import KnowledgeBaseView from "./components/KnowledgeBaseView";
import LoginScreen from "./components/LoginScreen";
import OperationsView from "./components/OperationsView";

const TOKEN_STORAGE_KEY = "eyes_clinic_dashboard_token";

export default function App() {
  const [token, setToken] = useState(() => localStorage.getItem(TOKEN_STORAGE_KEY) || "");
  const [user, setUser] = useState(null);
  const [authChecked, setAuthChecked] = useState(false);

  const [activeTab, setActiveTab] = useState("inbox");
  const [wsStatus, setWsStatus] = useState("disconnected");
  const [alertBanner, setAlertBanner] = useState("");

  const [conversations, setConversations] = useState([]);
  const [convStatusFilter, setConvStatusFilter] = useState("all");
  const [selectedConvId, setSelectedConvId] = useState("");
  const [activeThread, setActiveThread] = useState(null);
  const [loadingThread, setLoadingThread] = useState(false);

  const [appointments, setAppointments] = useState([]);
  const [apptFilter, setApptFilter] = useState("all");
  const [orders, setOrders] = useState([]);
  const [orderFilter, setOrderFilter] = useState("all");
  const [documents, setDocuments] = useState([]);

  const selectedConvRef = useRef(selectedConvId);
  selectedConvRef.current = selectedConvId;

  const logout = useCallback(() => {
    localStorage.removeItem(TOKEN_STORAGE_KEY);
    setToken("");
    setUser(null);
    setConversations([]);
    setActiveThread(null);
    setSelectedConvId("");
  }, []);

  const refreshConversations = useCallback(
    async (status = convStatusFilter) => {
      if (!token) return;
      const data = await api.listConversations(token, status);
      setConversations(data.conversations || []);
      if (!selectedConvRef.current && data.conversations?.length > 0) {
        setSelectedConvId(data.conversations[0].id);
      }
    },
    [token, convStatusFilter]
  );

  const refreshThread = useCallback(
    async (convId) => {
      if (!token || !convId) return;
      setLoadingThread(true);
      try {
        const data = await api.getConversationMessages(token, convId);
        setActiveThread(data);
      } finally {
        setLoadingThread(false);
      }
    },
    [token]
  );

  const refreshOperations = useCallback(async () => {
    if (!token) return;
    const [apptData, orderData] = await Promise.all([
      api.listAppointments(token, apptFilter),
      api.listOrders(token, orderFilter),
    ]);
    setAppointments(apptData.appointments || []);
    setOrders(orderData.orders || []);
  }, [token, apptFilter, orderFilter]);

  const refreshDocuments = useCallback(async () => {
    if (!token) return;
    const data = await api.listDocuments(token);
    setDocuments(data.documents || []);
  }, [token]);

  useEffect(() => {
    if (!token) {
      setAuthChecked(true);
      return;
    }
    let cancelled = false;
    api
      .me(token)
      .then((me) => {
        if (!cancelled) {
          setUser(me);
          setAuthChecked(true);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          if (err instanceof ApiError && err.status === 401) {
            logout();
          }
          setAuthChecked(true);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [token, logout]);

  useEffect(() => {
    if (!user) return;
    refreshConversations(convStatusFilter).catch(() => {});
  }, [user, convStatusFilter, refreshConversations]);

  useEffect(() => {
    if (!user || !selectedConvId) {
      setActiveThread(null);
      return;
    }
    refreshThread(selectedConvId).catch(() => {});
  }, [user, selectedConvId, refreshThread]);

  useEffect(() => {
    if (!user) return;
    refreshOperations().catch(() => {});
  }, [user, refreshOperations]);

  useEffect(() => {
    if (!user) return;
    refreshDocuments().catch(() => {});
  }, [user, refreshDocuments]);

  useEffect(() => {
    if (!user || !token) return undefined;
    return createDashboardSocket(
      token,
      (event) => {
        if (event.type === "message_received" || event.type === "message_sent") {
          refreshConversations().catch(() => {});
          if (event.data?.conversation_id === selectedConvRef.current) {
            refreshThread(selectedConvRef.current).catch(() => {});
          }
        } else if (event.type === "handoff_alert") {
          const who = event.data?.customer_name || event.data?.wa_id || "A patient";
          setAlertBanner(`${who} requested human clinic assistance.`);
          refreshConversations().catch(() => {});
          if (event.data?.conversation_id === selectedConvRef.current) {
            refreshThread(selectedConvRef.current).catch(() => {});
          }
        } else if (event.type === "conversation_updated") {
          refreshConversations().catch(() => {});
          if (event.data?.id === selectedConvRef.current) {
            refreshThread(selectedConvRef.current).catch(() => {});
          }
        }
      },
      setWsStatus
    );
  }, [user, token, refreshConversations, refreshThread]);

  const handleLogin = async (email, password) => {
    const res = await api.login(email, password);
    localStorage.setItem(TOKEN_STORAGE_KEY, res.access_token);
    setToken(res.access_token);
    setUser({ email: res.email, business_name: res.business_name });
  };

  const handleToggleAI = async (convId, aiEnabled) => {
    await api.toggleConversationAI(token, convId, aiEnabled);
    await Promise.all([refreshConversations(), refreshThread(convId)]);
  };

  const handleSendReply = async (convId, content) => {
    await api.sendHumanReply(token, convId, content);
    await Promise.all([refreshConversations(), refreshThread(convId)]);
  };

  const handleUpdateApptStatus = async (id, status) => {
    await api.updateAppointmentStatus(token, id, status);
    await refreshOperations();
  };

  const handleUpdateOrderStatus = async (id, status) => {
    await api.updateOrderStatus(token, id, status);
    await refreshOperations();
  };

  const handleUploadDoc = async (file) => {
    const res = await api.uploadDocument(token, file);
    await refreshDocuments();
    return res;
  };

  const handleDeleteDoc = async (docId) => {
    await api.deleteDocument(token, docId);
    await refreshDocuments();
  };

  if (!authChecked) {
    return (
      <div className="min-h-screen flex items-center justify-center text-sm text-slate-500">
        Loading dashboard...
      </div>
    );
  }

  if (!user) {
    return <LoginScreen onLogin={handleLogin} />;
  }

  const needsHumanCount = conversations.filter((c) => c.status === "needs_human").length;

  return (
    <div className="min-h-screen flex flex-col bg-slate-50">
      {/* Top Navigation */}
      <header className="bg-white border-b border-slate-200 sticky top-0 z-20">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="h-9 w-9 rounded-lg bg-clinic-600 text-white flex items-center justify-center">
              <Eye className="h-5 w-5" />
            </div>
            <div>
              <h1 className="font-bold text-slate-900 leading-tight">
                {user.business_name || "The Eyes Clinic"}
              </h1>
              <div className="flex items-center gap-1.5 text-[11px] text-slate-500">
                <span
                  className={`inline-block h-2 w-2 rounded-full ${
                    wsStatus === "connected"
                      ? "bg-emerald-500"
                      : wsStatus === "reconnecting"
                      ? "bg-amber-500"
                      : "bg-slate-400"
                  }`}
                />
                <span>
                  {wsStatus === "connected"
                    ? "Live Connected"
                    : wsStatus === "reconnecting"
                    ? "Reconnecting..."
                    : "Offline"}
                </span>
              </div>
            </div>
          </div>

          <nav className="flex items-center gap-1.5">
            {[
              { id: "inbox", label: "Live Inbox", icon: MessageSquare, badge: needsHumanCount },
              { id: "operations", label: "Orders & Bookings", icon: CalendarCheck },
              { id: "knowledge", label: "Knowledge Base", icon: BookOpen },
            ].map((item) => {
              const Icon = item.icon;
              const active = activeTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setActiveTab(item.id)}
                  className={`inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-sm font-medium transition-colors ${
                    active
                      ? "bg-clinic-50 text-clinic-700 border border-clinic-100"
                      : "text-slate-600 hover:bg-slate-100"
                  }`}
                >
                  <Icon className="h-4 w-4" />
                  <span className="hidden sm:inline">{item.label}</span>
                  {item.badge > 0 && (
                    <span className="px-1.5 py-0.5 text-[11px] font-semibold rounded-full bg-amber-500 text-white">
                      {item.badge}
                    </span>
                  )}
                </button>
              );
            })}
          </nav>

          <div className="flex items-center gap-3">
            <span className="hidden md:inline text-xs text-slate-500">{user.email}</span>
            <button
              type="button"
              onClick={logout}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium text-slate-600 hover:bg-slate-100 border border-slate-200"
            >
              <LogOut className="h-3.5 w-3.5" />
              Sign Out
            </button>
          </div>
        </div>
      </header>

      {/* Handoff Alert Toast */}
      {alertBanner && (
        <div className="max-w-7xl w-full mx-auto px-4 sm:px-6 pt-3">
          <div className="bg-amber-50 border border-amber-200 text-amber-900 rounded-xl px-4 py-2.5 flex items-center justify-between gap-3 text-sm">
            <div className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 text-amber-600 shrink-0" />
              <span>{alertBanner}</span>
            </div>
            <button
              type="button"
              onClick={() => setAlertBanner("")}
              className="text-xs font-medium text-amber-800 hover:underline"
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      {/* Main Content */}
      <main className="flex-1 max-w-7xl w-full mx-auto p-4 sm:p-6">
        {activeTab === "inbox" && (
          <InboxView
            conversations={conversations}
            statusFilter={convStatusFilter}
            onStatusFilterChange={setConvStatusFilter}
            selectedId={selectedConvId}
            onSelectConversation={setSelectedConvId}
            activeThread={activeThread}
            loadingThread={loadingThread}
            onToggleAI={handleToggleAI}
            onSendReply={handleSendReply}
          />
        )}
        {activeTab === "operations" && (
          <OperationsView
            appointments={appointments}
            orders={orders}
            apptFilter={apptFilter}
            orderFilter={orderFilter}
            onApptFilterChange={setApptFilter}
            onOrderFilterChange={setOrderFilter}
            onUpdateAppointmentStatus={handleUpdateApptStatus}
            onUpdateOrderStatus={handleUpdateOrderStatus}
          />
        )}
        {activeTab === "knowledge" && (
          <KnowledgeBaseView
            documents={documents}
            onUpload={handleUploadDoc}
            onDelete={handleDeleteDoc}
          />
        )}
      </main>
    </div>
  );
}
