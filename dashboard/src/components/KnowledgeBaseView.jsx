import { useRef, useState } from "react";
import { FileText, Trash2, UploadCloud } from "lucide-react";

function formatDate(iso) {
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

export default function KnowledgeBaseView({ documents, onUpload, onDelete }) {
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [deletingId, setDeletingId] = useState("");
  const [pendingDelete, setPendingDelete] = useState(null);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const fileInputRef = useRef(null);
  const dialogRef = useRef(null);

  const handleFiles = async (fileList) => {
    const file = fileList?.[0];
    if (!file) return;
    setError("");
    setSuccess("");
    setUploading(true);
    try {
      const res = await onUpload(file);
      setSuccess(
        `Indexed "${res.document.filename}" (${res.document.chunk_count} chunks).`
      );
    } catch (err) {
      setError(err.message || "Failed to upload document");
    } finally {
      setUploading(false);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
    }
  };

  const openConfirmDelete = (doc) => {
    setPendingDelete(doc);
    dialogRef.current?.showModal();
  };

  const closeConfirmDelete = () => {
    dialogRef.current?.close();
    setPendingDelete(null);
  };

  const confirmDelete = async () => {
    if (!pendingDelete) return;
    const doc = pendingDelete;
    closeConfirmDelete();
    setDeletingId(doc.id);
    setError("");
    setSuccess("");
    try {
      await onDelete(doc.id);
      setSuccess(`Removed "${doc.filename}" from Qdrant and PostgreSQL.`);
    } catch (err) {
      setError(err.message || "Failed to delete document");
    } finally {
      setDeletingId("");
    }
  };

  return (
    <div className="space-y-6">
      {/* Drag-and-Drop Uploader */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-sm p-6">
        <h2 className="font-semibold text-slate-900 mb-1">Upload Clinic Knowledge Document</h2>
        <p className="text-xs text-slate-500 mb-4">
          Supported formats: PDF, DOCX, TXT, MD (max 15 MB). Uploaded files are chunked and
          indexed immediately into Qdrant for WhatsApp AI replies.
        </p>

        <div
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            handleFiles(e.dataTransfer.files);
          }}
          onClick={() => !uploading && fileInputRef.current?.click()}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => {
            if ((e.key === "Enter" || e.key === " ") && !uploading) {
              e.preventDefault();
              fileInputRef.current?.click();
            }
          }}
          className={`border-2 border-dashed rounded-xl p-8 text-center cursor-pointer transition-colors ${
            dragging
              ? "border-clinic-600 bg-sky-50"
              : "border-slate-300 hover:border-clinic-600 hover:bg-slate-50"
          }`}
        >
          <input
            ref={fileInputRef}
            type="file"
            accept=".pdf,.docx,.txt,.md"
            className="hidden"
            onChange={(e) => handleFiles(e.target.files)}
          />
          <UploadCloud className="h-9 w-9 text-clinic-600 mx-auto mb-2" />
          <p className="text-sm font-medium text-slate-800">
            {uploading
              ? "Extracting, embedding, and indexing into Qdrant..."
              : "Drag and drop a clinic document here, or click to browse"}
          </p>
          <p className="text-xs text-slate-500 mt-1">.pdf, .docx, .txt, .md</p>
        </div>

        {error && (
          <div
            role="alert"
            className="mt-4 text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-4 py-2.5"
          >
            {error}
          </div>
        )}
        {success && (
          <div className="mt-4 text-sm text-emerald-800 bg-emerald-50 border border-emerald-200 rounded-lg px-4 py-2.5">
            {success}
          </div>
        )}
      </section>

      {/* Indexed Documents Table */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-200 flex items-center gap-2">
          <FileText className="h-5 w-5 text-clinic-600" />
          <h2 className="font-semibold text-slate-900">Indexed Documents</h2>
          <span className="text-xs px-2 py-0.5 rounded-full bg-slate-100 text-slate-600">
            {documents.length}
          </span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-sm">
            <thead className="bg-slate-50 text-slate-600 border-b border-slate-200 text-xs uppercase">
              <tr>
                <th className="py-3 px-4 font-semibold">Filename</th>
                <th className="py-3 px-4 font-semibold">Status</th>
                <th className="py-3 px-4 font-semibold">Chunks</th>
                <th className="py-3 px-4 font-semibold">Uploaded (PKT)</th>
                <th className="py-3 px-4 font-semibold text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {documents.length === 0 ? (
                <tr>
                  <td colSpan={5} className="py-8 text-center text-slate-500">
                    No knowledge documents indexed yet.
                  </td>
                </tr>
              ) : (
                documents.map((doc) => (
                  <tr key={doc.id} className="hover:bg-slate-50/70">
                    <td className="py-3 px-4 font-medium text-slate-900">{doc.filename}</td>
                    <td className="py-3 px-4">
                      <span
                        className={`inline-flex px-2.5 py-0.5 rounded-full text-xs font-medium ${
                          doc.status === "indexed"
                            ? "bg-emerald-100 text-emerald-800"
                            : doc.status === "failed"
                            ? "bg-red-100 text-red-800"
                            : "bg-amber-100 text-amber-800"
                        }`}
                      >
                        {doc.status}
                      </span>
                    </td>
                    <td className="py-3 px-4 text-slate-700">{doc.chunk_count}</td>
                    <td className="py-3 px-4 text-slate-600 whitespace-nowrap">
                      {formatDate(doc.uploaded_at)}
                    </td>
                    <td className="py-3 px-4 text-right">
                      <button
                        type="button"
                        disabled={deletingId === doc.id}
                        onClick={() => openConfirmDelete(doc)}
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium text-red-700 hover:bg-red-50 disabled:opacity-50 transition-colors"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        {deletingId === doc.id ? "Deleting..." : "Delete"}
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Native Confirmation Modal */}
      <dialog
        ref={dialogRef}
        onCancel={closeConfirmDelete}
        className="rounded-xl p-0 border border-slate-200 shadow-xl max-w-sm w-full"
      >
        <div className="p-5 space-y-3">
          <h3 className="text-base font-semibold text-slate-900">Delete Document?</h3>
          <p className="text-sm text-slate-600">
            Remove <strong>{pendingDelete?.filename}</strong> from the Qdrant vector store and
            PostgreSQL? The AI will stop answering from it immediately.
          </p>
          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={closeConfirmDelete}
              className="px-3.5 py-1.5 rounded-lg text-sm font-medium text-slate-700 hover:bg-slate-100"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={confirmDelete}
              className="px-3.5 py-1.5 rounded-lg text-sm font-medium bg-red-600 hover:bg-red-700 text-white"
            >
              Delete
            </button>
          </div>
        </div>
      </dialog>
    </div>
  );
}
