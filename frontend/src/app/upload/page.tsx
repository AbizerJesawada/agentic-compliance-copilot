"use client";

import { FormEvent, useEffect, useRef, useState, DragEvent } from "react";
import { API_BASE_URL, apiFetch, errorDetail, request } from "@/lib/api";
import { useRequestController } from "@/lib/use-request-controller";
import {
  AlertCircle,
  CheckCircle2,
  FileText,
  LoaderCircle,
  Upload,
  X,
} from "lucide-react";

const ALLOWED_TYPES = [".pdf", ".docx", ".txt", ".csv"];

type UploadResult = {
  message: string;
  original_filename: string;
  size_bytes: number;
  character_count: number;
  extracted_text_path: string;
  text_preview: string;
  extraction_warning: string | null;
  recommended_strategy: {
    chunking_method: string;
    reason: string;
    ocr_required: boolean;
  };
};

type UploadJob = {
  id: string;
  status: "queued" | "running" | "completed" | "failed";
  stage: string;
  error: string | null;
  result: UploadResult | null;
  attempts: number;
};

export default function UploadPage() {
  const task = useRequestController();
  const [queueUpload, setQueueUpload] = useState(false);
  const [job, setJob] = useState<UploadJob | null>(null);
  const [pollVersion, setPollVersion] = useState(0);
  const jobId = job?.id;
  const [file, setFile] = useState<File | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [isUploading, setIsUploading] = useState(false);
  const [result, setResult] = useState<UploadResult | null>(null);
  const [error, setError] = useState("");

  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!jobId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function poll() {
      try {
        const current = await request<UploadJob>(`/documents/jobs/${encodeURIComponent(jobId!)}`, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setJob(current);
        if (current.status === "completed") { setResult(current.result); return; }
        if (current.status === "failed") { setError(current.error || "Document processing failed. You can retry this job."); return; }
        timer = setTimeout(poll, 2000);
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : "Could not read job progress. Reload status to retry.");
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [jobId, pollVersion]);

  async function refreshJob(retry = false) {
    if (!job) return;
    const signal = task.start();
    setIsUploading(true);
    setError("");
    try {
      if (retry) {
        const completed = await request<UploadResult>(`/documents/jobs/${encodeURIComponent(job.id)}/retry`, { method: "POST", signal });
        if (!signal.aborted) setResult(completed);
      }
      const current = await request<UploadJob>(`/documents/jobs/${encodeURIComponent(job.id)}`, { signal });
      if (signal.aborted) return;
      setJob(current);
      if (current.status === "queued" || current.status === "running") setPollVersion((version) => version + 1);
      if (current.status === "completed") setResult(current.result);
      if (current.status === "failed") setError(current.error || "Document processing failed.");
    } catch (failure) {
      if (!signal.aborted) setError(failure instanceof Error ? failure.message : "Job request failed.");
    } finally { if (!signal.aborted) setIsUploading(false); }
  }

  function isValidFile(file: File) {
    const ext = "." + file.name.split(".").pop()?.toLowerCase();
    return ALLOWED_TYPES.includes(ext);
  }

  function handleDragOver(event: DragEvent) {
    event.preventDefault();
    setIsDragging(true);
  }

  function handleDragLeave() {
    setIsDragging(false);
  }

  function handleDrop(event: DragEvent) {
    event.preventDefault();
    setIsDragging(false);

    const droppedFile = event.dataTransfer.files[0];

    if (isUploading) return;
    if (droppedFile && isValidFile(droppedFile)) {
      task.cancel();
      setJob(null);
      setFile(droppedFile);
      setResult(null);
      setError("");
    } else {
      setError("Unsupported file type. Allowed: PDF, DOCX, TXT, CSV.");
    }
  }

  function handleFileSelect(event: React.ChangeEvent<HTMLInputElement>) {
    const selectedFile = event.target.files?.[0];

    if (isUploading) return;
    if (selectedFile && isValidFile(selectedFile)) {
      task.cancel();
      setJob(null);
      setFile(selectedFile);
      setResult(null);
      setError("");
    }
  }

  async function handleUpload(event: FormEvent) {
    event.preventDefault();

    if (!file) return;

    const signal = task.start();
    setIsUploading(true);
    setError("");
    setResult(null);
    setJob(null);

    const formData = new FormData();
    formData.append("file", file);

    try {
      const response = await apiFetch(`${API_BASE_URL}/documents/upload${queueUpload ? "?defer_processing=true" : ""}`, {
        method: "POST",
        body: formData,
        signal,
      });

      if (!response.ok) {
        throw new Error(await errorDetail(response, "Upload failed."));
      }

      if (response.status === 202) {
        const data: { job: UploadJob } = await response.json();
        if (!signal.aborted) setJob(data.job);
      } else {
        const data: UploadResult = await response.json();
        if (!signal.aborted) setResult(data);
      }
    } catch (err) {
      if (!signal.aborted) setError(err instanceof Error ? err.message : "Upload failed.");
    } finally {
      if (!signal.aborted) setIsUploading(false);
    }
  }

  function resetUpload() {
    task.cancel();
    setIsUploading(false);
    setJob(null);
    setFile(null);
    setResult(null);
    setError("");

    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  }

  return (
    <main className="mx-auto max-w-2xl px-6 py-10">
      <h1 className="text-2xl font-bold">Upload Document</h1>

      <p className="mt-2 text-sm text-zinc-400">
        Upload PDF, DOCX, TXT, or CSV files for compliance indexing.
      </p>

      <form onSubmit={handleUpload} aria-busy={isUploading} className="mt-8">
        <label className="mb-4 flex items-start gap-2 text-sm text-zinc-300">
          <input type="checkbox" checked={queueUpload} disabled={isUploading} onChange={(event) => setQueueUpload(event.target.checked)} />
          Queue processing in the background (requires the document worker; Compose starts it automatically)
        </label>
        <button type="button" disabled={isUploading} onClick={() => fileInputRef.current?.click()} className="mb-3 rounded border border-zinc-700 px-3 py-2 text-sm">Browse files</button>
        <div
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
          onClick={() => fileInputRef.current?.click()}
          className={`flex cursor-pointer flex-col items-center justify-center rounded-lg border-2 border-dashed p-12 transition ${
            isDragging
              ? "border-teal-400 bg-teal-400/10"
              : "border-zinc-700 bg-zinc-900 hover:border-zinc-500"
          }`}
        >
          {file ? (
            <div className="flex items-center gap-3">
              <FileText className="text-teal-400" size={24} />

              <div>
                <p className="text-sm font-medium">{file.name}</p>

                <p className="text-xs text-zinc-500">
                  {(file.size / 1024).toFixed(1)} KB
                </p>
              </div>

              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  resetUpload();
                }}
                aria-label="Remove selected file"
                className="ml-4 rounded p-1 hover:bg-zinc-800"
              >
                <X size={16} />
              </button>
            </div>
          ) : (
            <>
              <Upload className="text-zinc-500" size={32} />

              <p className="mt-4 text-sm text-zinc-400">
                Drop a file here or click to browse
              </p>

              <p className="mt-2 text-xs text-zinc-600">
                PDF, DOCX, TXT, or CSV
              </p>
            </>
          )}

          <input
            ref={fileInputRef}
            type="file"
            disabled={isUploading}
            aria-label="Document file"
            accept=".pdf,.docx,.txt,.csv"
            onChange={handleFileSelect}
            className="hidden"
          />
        </div>

        {file && (
          <button
            type="submit"
            disabled={isUploading}
            className="mt-6 flex h-11 w-full items-center justify-center gap-2 rounded-md bg-teal-400 text-sm font-semibold text-zinc-950 transition hover:bg-teal-300 disabled:cursor-not-allowed disabled:bg-zinc-700 disabled:text-zinc-500"
          >
            {isUploading ? (
              <>
                <LoaderCircle className="animate-spin" size={18} />
                Uploading...
              </>
            ) : (
              <>
                <Upload size={18} />
                Upload document
              </>
            )}
          </button>
        )}
      </form>

      {isUploading && <p role="status" className="mt-4 text-sm text-zinc-400">Waiting for upload processing. Navigating away stops waiting, not server work already started.</p>}
      {job && <section aria-label="Document processing job" className="mt-6 space-y-2 rounded border border-zinc-800 p-4">
        <p role="status">Processing: {job.status} · {job.stage.replaceAll("_", " ")}</p>
        <p className="break-all text-xs text-zinc-400">Job {job.id} · attempt {job.attempts}</p>
        {job.status === "queued" && <p className="text-sm text-zinc-400">Waiting for the document worker. Native deployments must run python -m app.document_worker.</p>}
        {job.error && <p role="alert" className="text-sm text-rose-300">{job.error}</p>}
        <div className="flex gap-3">
          <button type="button" disabled={isUploading} onClick={() => void refreshJob()} className="text-sm text-teal-300 underline">Reload status</button>
          {job.status === "failed" && <button type="button" disabled={isUploading} onClick={() => void refreshJob(true)} className="text-sm text-teal-300 underline">Retry failed job</button>}
        </div>
      </section>}
      {error && (
        <div role="alert" className="mt-6 flex items-start gap-3 rounded-md border border-rose-800 bg-rose-950/50 p-4 text-sm text-rose-300">
          <AlertCircle size={18} className="mt-0.5 shrink-0" />

          <p>{error}</p>
        </div>
      )}

      {result && (
        <div className="mt-6 space-y-4 rounded-md border border-zinc-800 bg-zinc-900 p-5">
          <div className="flex items-center gap-2 text-teal-300">
            <CheckCircle2 size={18} />

            <span className="text-sm font-medium">{result.message}</span>
          </div>

          <div className="grid grid-cols-2 gap-4 text-sm">
            <div>
              <p className="text-xs text-zinc-500">File</p>

              <p className="mt-1">{result.original_filename}</p>
            </div>

            <div>
              <p className="text-xs text-zinc-500">Size</p>

              <p className="mt-1">
                {(result.size_bytes / 1024).toFixed(1)} KB
              </p>
            </div>

            <div>
              <p className="text-xs text-zinc-500">Characters</p>

              <p className="mt-1">
                {result.character_count.toLocaleString()}
              </p>
            </div>

            <div>
              <p className="text-xs text-zinc-500">Chunking strategy</p>

              <p className="mt-1 capitalize">
                {result.recommended_strategy.chunking_method.replace("_", " ")}
              </p>
            </div>
          </div>

          {result.extraction_warning && (
            <div className="flex items-start gap-2 rounded-md bg-amber-950/50 p-3 text-xs text-amber-300">
              <AlertCircle size={14} className="mt-0.5 shrink-0" />

              <p>{result.extraction_warning}</p>
            </div>
          )}

          <div>
            <p className="text-xs text-zinc-500">Text preview</p>

            <pre className="mt-2 max-h-40 overflow-y-auto rounded bg-zinc-950 p-3 text-xs leading-5 text-zinc-400">
              {result.text_preview}
            </pre>
          </div>

          <div className="flex gap-2">
            <button
              type="button"
              onClick={resetUpload}
              className="flex h-9 items-center gap-2 rounded-md border border-zinc-700 px-4 text-sm text-zinc-300 transition hover:bg-zinc-800"
            >
              Upload another
            </button>
          </div>
        </div>
      )}
    </main>
  );
}
