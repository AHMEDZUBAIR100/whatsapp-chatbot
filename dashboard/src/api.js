const API_BASE = import.meta.env.VITE_API_BASE_URL || "";

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function request(path, { token, method = "GET", body, isFormData = false } = {}) {
  const headers = {};
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  if (!isFormData && body !== undefined) {
    headers["Content-Type"] = "application/json";
  }

  const response = await fetch(`${API_BASE}${path}`, {
    method,
    headers,
    body: isFormData ? body : body !== undefined ? JSON.stringify(body) : undefined,
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(data.detail || `Request failed (${response.status})`, response.status);
  }
  return data;
}

export const api = {
  login: (email, password) =>
    request("/api/auth/login", { method: "POST", body: { email, password } }),
  me: (token) => request("/api/auth/me", { token }),
  listConversations: (token, status = "all") =>
    request(`/api/conversations?status=${encodeURIComponent(status)}`, { token }),
  getConversationMessages: (token, conversationId) =>
    request(`/api/conversations/${encodeURIComponent(conversationId)}/messages`, { token }),
  toggleConversationAI: (token, conversationId, aiEnabled) =>
    request(`/api/conversations/${encodeURIComponent(conversationId)}/ai-toggle`, {
      token,
      method: "PATCH",
      body: { ai_enabled: aiEnabled },
    }),
  sendHumanReply: (token, conversationId, content) =>
    request(`/api/conversations/${encodeURIComponent(conversationId)}/reply`, {
      token,
      method: "POST",
      body: { content },
    }),
  listOrders: (token, status = "all") =>
    request(`/api/orders?status=${encodeURIComponent(status)}`, { token }),
  updateOrderStatus: (token, orderId, status) =>
    request(`/api/orders/${encodeURIComponent(orderId)}`, {
      token,
      method: "PATCH",
      body: { status },
    }),
  listAppointments: (token, status = "all") =>
    request(`/api/appointments?status=${encodeURIComponent(status)}`, { token }),
  updateAppointmentStatus: (token, appointmentId, status) =>
    request(`/api/appointments/${encodeURIComponent(appointmentId)}`, {
      token,
      method: "PATCH",
      body: { status },
    }),
  listDocuments: (token) => request("/api/documents", { token }),
  uploadDocument: (token, file) => {
    const formData = new FormData();
    formData.append("file", file);
    return request("/api/documents/upload", {
      token,
      method: "POST",
      body: formData,
      isFormData: true,
    });
  },
  deleteDocument: (token, docId) =>
    request(`/api/documents/${encodeURIComponent(docId)}`, {
      token,
      method: "DELETE",
    }),
};

export function createDashboardSocket(token, onEvent, onStatusChange) {
  let socket = null;
  let closedByUser = false;
  let retryAttempt = 0;
  let retryTimer = null;

  const buildWsUrl = () => {
    if (API_BASE) {
      const url = new URL(API_BASE);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      url.pathname = "/ws/dashboard";
      url.searchParams.set("token", token);
      return url.toString();
    }
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${protocol}//${window.location.host}/ws/dashboard?token=${encodeURIComponent(token)}`;
  };

  const connect = () => {
    if (closedByUser) return;
    onStatusChange?.("connecting");
    socket = new WebSocket(buildWsUrl());

    socket.onopen = () => {
      retryAttempt = 0;
      onStatusChange?.("connected");
    };

    socket.onmessage = (event) => {
      try {
        const parsed = JSON.parse(event.data);
        onEvent?.(parsed);
      } catch {
        // ignore malformed frames
      }
    };

    socket.onclose = () => {
      if (closedByUser) {
        onStatusChange?.("disconnected");
        return;
      }
      onStatusChange?.("reconnecting");
      const delayMs = Math.min(1000 * 2 ** retryAttempt, 15000);
      retryAttempt += 1;
      retryTimer = window.setTimeout(connect, delayMs);
    };

    socket.onerror = () => {
      socket?.close();
    };
  };

  connect();

  return () => {
    closedByUser = true;
    if (retryTimer !== null) {
      window.clearTimeout(retryTimer);
    }
    socket?.close();
  };
}
