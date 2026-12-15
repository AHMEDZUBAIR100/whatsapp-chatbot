import { useState } from "react";
import { CalendarClock, Package } from "lucide-react";

function formatLocalDateTime(iso) {
  if (!iso) return "";
  try {
    return new Intl.DateTimeFormat("en-PK", {
      timeZone: "Asia/Karachi",
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }).format(new Date(iso));
  } catch {
    return iso;
  }
}

export default function OperationsView({
  appointments,
  orders,
  apptFilter,
  orderFilter,
  onApptFilterChange,
  onOrderFilterChange,
  onUpdateAppointmentStatus,
  onUpdateOrderStatus,
}) {
  const [busyId, setBusyId] = useState("");
  const [error, setError] = useState("");

  const handleApptChange = async (id, status) => {
    setBusyId(id);
    setError("");
    try {
      await onUpdateAppointmentStatus(id, status);
    } catch (err) {
      setError(err.message || "Failed to update appointment");
    } finally {
      setBusyId("");
    }
  };

  const handleOrderChange = async (id, status) => {
    setBusyId(id);
    setError("");
    try {
      await onUpdateOrderStatus(id, status);
    } catch (err) {
      setError(err.message || "Failed to update order");
    } finally {
      setBusyId("");
    }
  };

  return (
    <div className="space-y-6">
      {error && (
        <div
          role="alert"
          className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-4 py-2.5"
        >
          {error}
        </div>
      )}

      {/* Clinic Appointments Section */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-200 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <CalendarClock className="h-5 w-5 text-clinic-600" />
            <h2 className="font-semibold text-slate-900">Clinic Appointments</h2>
            <span className="text-xs px-2 py-0.5 rounded-full bg-slate-100 text-slate-600">
              {appointments.length}
            </span>
          </div>
          <select
            value={apptFilter}
            onChange={(e) => onApptFilterChange(e.target.value)}
            aria-label="Filter appointments by status"
            className="text-sm rounded-lg border border-slate-300 px-3 py-1.5 bg-white focus:outline-none focus:ring-2 focus:ring-clinic-600"
          >
            <option value="all">All Statuses</option>
            <option value="booked">Booked</option>
            <option value="rescheduled">Rescheduled</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-sm">
            <thead className="bg-slate-50 text-slate-600 border-b border-slate-200 text-xs uppercase">
              <tr>
                <th className="py-3 px-4 font-semibold">Patient</th>
                <th className="py-3 px-4 font-semibold">Service</th>
                <th className="py-3 px-4 font-semibold">Scheduled (PKT)</th>
                <th className="py-3 px-4 font-semibold">Notes</th>
                <th className="py-3 px-4 font-semibold">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {appointments.length === 0 ? (
                <tr>
                  <td colSpan={5} className="py-8 text-center text-slate-500">
                    No appointments found.
                  </td>
                </tr>
              ) : (
                appointments.map((appt) => (
                  <tr key={appt.id} className="hover:bg-slate-50/70">
                    <td className="py-3 px-4">
                      <div className="font-medium text-slate-900">{appt.customer_name}</div>
                      <div className="text-xs text-slate-500">+{appt.wa_id}</div>
                    </td>
                    <td className="py-3 px-4 font-medium text-slate-800">
                      {appt.service_name}
                    </td>
                    <td className="py-3 px-4 text-slate-700 whitespace-nowrap">
                      {formatLocalDateTime(appt.scheduled_at)}
                    </td>
                    <td className="py-3 px-4 text-slate-500 max-w-xs truncate">
                      {appt.notes || "—"}
                    </td>
                    <td className="py-3 px-4">
                      <select
                        value={appt.status}
                        disabled={busyId === appt.id}
                        onChange={(e) => handleApptChange(appt.id, e.target.value)}
                        aria-label={`Status for ${appt.customer_name} appointment`}
                        className="text-xs font-medium rounded-lg border border-slate-300 px-2.5 py-1.5 bg-white focus:outline-none focus:ring-2 focus:ring-clinic-600"
                      >
                        <option value="booked">Booked</option>
                        <option value="rescheduled">Rescheduled</option>
                        <option value="cancelled">Cancelled</option>
                      </select>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Optical & Product Orders Section */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-200 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Package className="h-5 w-5 text-clinic-600" />
            <h2 className="font-semibold text-slate-900">Optical & Clinic Orders</h2>
            <span className="text-xs px-2 py-0.5 rounded-full bg-slate-100 text-slate-600">
              {orders.length}
            </span>
          </div>
          <select
            value={orderFilter}
            onChange={(e) => onOrderFilterChange(e.target.value)}
            aria-label="Filter orders by status"
            className="text-sm rounded-lg border border-slate-300 px-3 py-1.5 bg-white focus:outline-none focus:ring-2 focus:ring-clinic-600"
          >
            <option value="all">All Statuses</option>
            <option value="pending">Pending</option>
            <option value="confirmed">Confirmed</option>
            <option value="shipped">Shipped</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-sm">
            <thead className="bg-slate-50 text-slate-600 border-b border-slate-200 text-xs uppercase">
              <tr>
                <th className="py-3 px-4 font-semibold">Order #</th>
                <th className="py-3 px-4 font-semibold">Patient</th>
                <th className="py-3 px-4 font-semibold">Items</th>
                <th className="py-3 px-4 font-semibold">Total (PKR)</th>
                <th className="py-3 px-4 font-semibold">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {orders.length === 0 ? (
                <tr>
                  <td colSpan={5} className="py-8 text-center text-slate-500">
                    No orders found.
                  </td>
                </tr>
              ) : (
                orders.map((order) => (
                  <tr key={order.id} className="hover:bg-slate-50/70">
                    <td className="py-3 px-4 font-mono text-xs font-semibold text-slate-900">
                      {order.order_number}
                    </td>
                    <td className="py-3 px-4">
                      <div className="font-medium text-slate-900">{order.customer_name}</div>
                      <div className="text-xs text-slate-500">+{order.wa_id}</div>
                    </td>
                    <td className="py-3 px-4 text-slate-700">
                      {(order.items || [])
                        .map((i) => `${i.quantity || 1}x ${i.name}`)
                        .join(", ") || "—"}
                    </td>
                    <td className="py-3 px-4 font-medium text-slate-900 whitespace-nowrap">
                      PKR {Number(order.total_amount).toLocaleString()}
                    </td>
                    <td className="py-3 px-4">
                      <select
                        value={order.status}
                        disabled={busyId === order.id}
                        onChange={(e) => handleOrderChange(order.id, e.target.value)}
                        aria-label={`Status for order ${order.order_number}`}
                        className="text-xs font-medium rounded-lg border border-slate-300 px-2.5 py-1.5 bg-white focus:outline-none focus:ring-2 focus:ring-clinic-600"
                      >
                        <option value="pending">Pending</option>
                        <option value="confirmed">Confirmed</option>
                        <option value="shipped">Shipped</option>
                        <option value="cancelled">Cancelled</option>
                      </select>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
