export interface PackageData {
  name: string;
  current_version: string;
  latest_version: string;
  ecosystem: string;
  severity: string;
  file_path: string;
  resolved_from?: string;
  cves?: { cve_id: string; summary: string; severity?: string }[];
  message?: string;
  advisories_checked?: boolean;
}
