import { useEffect, useState, useCallback } from "react";
import { API, authFetch } from "../api";
import { useI18n } from "../i18n";

interface GitFile {
  status: string;
  path: string;
}

interface GitPanelProps {
  isLoggedIn: boolean;
  vmName?: string | null;
  workDir?: string;
  onSelectFile: (path: string) => void;
  refreshKey?: number;
}

const STATUS_LABELS: Record<string, { label: string; color: string }> = {
  M: { label: "M", color: "text-sol-yellow" },
  A: { label: "A", color: "text-sol-green" },
  D: { label: "D", color: "text-sol-red" },
  R: { label: "R", color: "text-sol-blue" },
  C: { label: "C", color: "text-sol-cyan" },
  "?": { label: "U", color: "text-sol-base01" },
  "??": { label: "U", color: "text-sol-base01" },
};

function getStatusInfo(status: string) {
  return STATUS_LABELS[status] || { label: status, color: "text-sol-base0" };
}

function getFileName(path: string): string {
  const slash = path.lastIndexOf("/");
  return slash >= 0 ? path.slice(slash + 1) : path;
}

function getDirName(path: string): string {
  const slash = path.lastIndexOf("/");
  return slash >= 0 ? path.slice(0, slash) : "";
}

export default function GitPanel({ isLoggedIn, vmName, workDir, onSelectFile, refreshKey }: GitPanelProps) {
  const { t } = useI18n();
  const [files, setFiles] = useState<GitFile[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [discarding, setDiscarding] = useState<string | null>(null);
  const vmQuery = (vmName ? `&vm_name=${encodeURIComponent(vmName)}` : "") + (workDir ? `&work_dir=${encodeURIComponent(workDir)}` : "");

  const refresh = useCallback(() => {
    if (!isLoggedIn) return;
    setLoading(true);
    setError(null);
    authFetch(`${API}/api/git/status?_=1${vmQuery}`)
      .then((res) => {
        if (!res.ok) throw new Error("Failed to fetch git status");
        return res.json();
      })
      .then((data) => {
        setFiles(data.files || []);
        setLoading(false);
      })
      .catch((e) => {
        setError(e.message);
        setLoading(false);
      });
  }, [isLoggedIn, vmQuery]);

  const discard = useCallback((path: string) => {
    if (!confirm(`Discard changes to ${path}?`)) return;
    setDiscarding(path);
    authFetch(`${API}/api/git/discard?path=${encodeURIComponent(path)}${vmQuery}`, { method: "POST" })
      .then((res) => {
        if (!res.ok) throw new Error("Failed to discard");
        setDiscarding(null);
        refresh();
      })
      .catch(() => {
        setDiscarding(null);
      });
  }, [vmQuery, refresh]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  useEffect(() => {
    if (refreshKey === undefined || refreshKey === 0) return;
    refresh();
  }, [refreshKey, refresh]);

  return (
    <div className="flex flex-col h-full">
      {/* Header */}
      <div className="flex items-center justify-between px-3 py-2 border-b border-sol-base02 shrink-0">
        <span className="text-xs font-semibold text-sol-base1 uppercase tracking-wider">{t("git.sourceControl")}</span>
        <button
          onClick={refresh}
          className="text-sol-base01 hover:text-sol-base1 cursor-pointer p-0.5"
          title={t("shell.refresh")}
        >
          <svg className="w-3.5 h-3.5" viewBox="0 0 16 16" fill="currentColor">
            <path d="M8 1a7 7 0 0 1 7 7h-1.5A5.5 5.5 0 0 0 8 2.5V5L4.5 2 8 -1v2zm0 14a7 7 0 0 1-7-7h1.5A5.5 5.5 0 0 0 8 13.5V11l3.5 3L8 17v-2z" />
          </svg>
        </button>
      </div>

      {/* File list */}
      <div className="flex-1 overflow-y-auto">
        {loading && files.length === 0 && (
          <p className="text-sol-base01 italic text-xs p-3">{t("list.loading")}</p>
        )}
        {error && (
          <p className="text-sol-red text-xs p-3">{error}</p>
        )}
        {!loading && !error && files.length === 0 && (
          <p className="text-sol-base01 text-xs p-3">{t("git.noChanges")}</p>
        )}
        {files.map((file) => {
          const info = getStatusInfo(file.status);
          const dir = getDirName(file.path);
          return (
            <button
              key={file.path}
              onClick={() => onSelectFile(workDir ? `${workDir}/${file.path}` : file.path)}
              className="w-full flex items-center gap-2 px-3 py-1.5 text-left hover:bg-sol-base02 cursor-pointer group"
              title={file.path}
            >
              <span className={`text-xs font-mono font-bold shrink-0 w-4 text-center ${info.color}`}>
                {info.label}
              </span>
              <span className="text-sm text-sol-base1 shrink-0">
                {getFileName(file.path)}
              </span>
              {dir && (
                <span className="text-xs text-sol-base01 truncate min-w-0 ml-auto">
                  {dir}
                </span>
              )}
              <button
                onClick={(e) => {
                  e.stopPropagation();
                  discard(file.path);
                }}
                disabled={discarding === file.path}
                className="shrink-0 ml-auto text-sol-base01 hover:text-sol-red opacity-0 group-hover:opacity-100 transition-opacity cursor-pointer p-0.5"
                title={`Discard changes to ${file.path}`}
              >
                <svg className="w-3.5 h-3.5" viewBox="0 0 16 16" fill="currentColor">
                  <path d="M5.28 4.22a.75.75 0 0 0-1.06 1.06L6.94 8l-2.72 2.72a.75.75 0 1 0 1.06 1.06L8 9.06l2.72 2.72a.75.75 0 1 0 1.06-1.06L9.06 8l2.72-2.72a.75.75 0 0 0-1.06-1.06L8 6.94 5.28 4.22z" />
                </svg>
              </button>
            </button>
          );
        })}
      </div>
    </div>
  );
}
