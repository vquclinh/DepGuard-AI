import type { PackageData } from "./package";
import type {
  PreviewResponse,
  VerificationReport,
  ApplyResponse,
} from "../hooks/useDepGuard";

export type Project = {
  folder_path: string;
  packages: PackageData[];
  sample?: boolean;
};
export type Provider = { name: string; status: string };
export type Decision = {
  file_decision: "partial";
  hunks: Record<string, "accept" | "reject">;
};
export type Selection = Record<string, Decision>;
export const errorText = (error: unknown) =>
  error instanceof Error ? error.message : String(error);
export const fileName = (path: string) =>
  path.split(/[\\/]/).filter(Boolean).pop() || path;
export const keyOf = (file: string, id: string) => JSON.stringify([file, id]);
export const canUpgrade = (p: PackageData) =>
  !!p.latest_version &&
  p.latest_version !== "unknown" &&
  p.current_version !== "unknown" &&
  ["HIGH", "MEDIUM", "LOW", "CRITICAL"].includes(p.severity) &&
  p.latest_version !== p.current_version;
export const kind = (p: PackageData) => {
  if (!canUpgrade(p))
    return p.current_version === "unknown" || p.latest_version === "unknown"
      ? "Unknown"
      : p.current_version === p.latest_version
        ? "Current"
        : "Review";
  const a = p.current_version.replace(/^\D+/, "").split("."),
    b = p.latest_version.replace(/^\D+/, "").split(".");
  return a[0] !== b[0] ? "Major" : a[1] !== b[1] ? "Minor" : "Patch";
};
async function post<T>(path: string, body: object): Promise<T> {
  const response = await fetch("/api/" + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data)
    throw new Error(
      typeof data?.detail === "string"
        ? data.detail
        : "Local API unavailable. Check that the DepGuard server is running.",
    );
  return data;
}
export const example = (folder?: string) =>
  folder
    ? post<Project>("sample/report", { folder_path: folder })
    : post<Project>("sample", {});
export const sampleDiff = (folder: string, pkg: PackageData) =>
  post<PreviewResponse>("sample/preview", {
    folder_path: folder,
    package_info: pkg,
  });
export const verify = (session_id: string, decisions: Selection) =>
  post<VerificationReport>("check-selection", { session_id, decisions });
export const apply = (session_id: string, decisions: Selection) =>
  post<ApplyResponse>("apply", {
    session_id,
    decisions,
    strict: true,
    run_checks: false,
  });

export const manifestDiff = (folder: string, pkg: PackageData) =>
  post<PreviewResponse>("preview-manifest", {
    folder_path: folder,
    package_info: pkg,
  });
