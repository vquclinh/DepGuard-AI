import { useRef, useState } from "react";
import {
  ArrowRight,
  ArrowUpDown,
  Box,
  ChevronRight,
  CircleCheck,
  CircleHelp,
  FileText,
  Package,
  Search,
  X,
} from "lucide-react";
import type { PackageData } from "../lib/package";
import { canUpgrade, fileName, kind, type Project } from "../lib/workspace";

function key(p: PackageData) {
  return p.file_path + ":" + p.name;
}
function countIssues(p: PackageData) {
  return p.cves?.length ?? 0;
}
export function Inventory({
  project,
  prepare,
  busy,
  connected,
}: {
  project: Project;
  prepare: (p: PackageData, withModel?: boolean) => void;
  busy: boolean;
  connected: boolean;
}) {
  const [query, search] = useState("");
  const [filter, setFilter] = useState("All");
  const [selection, select] = useState("");
  const [sort, setSort] = useState(false);
  const searchBox = useRef<HTMLInputElement>(null);
  const all = project.packages;
  const filters = [
    { name: "All", match: () => true },
    { name: "Updates", match: canUpgrade },
    { name: "Advisories", match: (p: PackageData) => !!countIssues(p) },
    {
      name: "Unresolved",
      match: (p: PackageData) =>
        kind(p) === "Unknown" || p.advisories_checked === false,
    },
  ];
  const criteria = filters.find((f) => f.name === filter) ?? filters[0];
  const list = all.filter(
    (p) =>
      criteria.match(p) &&
      [p.name, p.ecosystem, fileName(p.file_path)]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  const ranks = ["Major", "Minor", "Patch", "Review", "Unknown", "Current"];
  list.sort((a, b) =>
    sort
      ? a.name.localeCompare(b.name)
      : countIssues(b) - countIssues(a) ||
        ranks.indexOf(kind(a)) - ranks.indexOf(kind(b)),
  );
  const selected = list.find((p) => key(p) === selection) ?? list[0];
  const counts = ["Major", "Minor", "Patch", "Current", "Unknown", "Review"]
    .map((name) => ({
      name,
      total: all.filter((p) => kind(p) === name).length,
    }))
    .filter((c) => c.total > 0);
  const changeable = all.filter(canUpgrade).length;
  return (
    <>
      <section className="overview box" aria-label="Scan summary">
        <div className="metric">
          <span>Packages</span>
          <strong>{all.length}</strong>
        </div>
        <div className="metric">
          <span>Updates</span>
          <strong>{changeable}</strong>
        </div>
        <div className="metric">
          <span>Advisories</span>
          <strong>{all.reduce((n, p) => n + countIssues(p), 0)}</strong>
        </div>
        <div className="distribution">
          <div className="bar" aria-hidden="true">
            {counts.map((c) => (
              <i key={c.name} className={c.name} style={{ flex: c.total }} />
            ))}
          </div>
          <div className="legend">
            {counts.map((c) => (
              <span key={c.name}>
                <i className={c.name} />
                {c.name} <b>{c.total}</b>
              </span>
            ))}
          </div>
        </div>
      </section>
      <div className="toolbar">
        <div className="filters">
          {filters.map((f) => (
            <button
              key={f.name}
              aria-pressed={filter === f.name}
              onClick={() => setFilter(f.name)}
            >
              {f.name} <small>{all.filter(f.match).length}</small>
            </button>
          ))}
        </div>
        <div className="search">
          <Search />
          <input
            ref={searchBox}
            type="search"
            aria-label="Filter packages"
            value={query}
            onChange={(e) => search(e.target.value)}
            placeholder="Find a package"
            onKeyDown={(e) => {
              if (e.key === "Escape") search("");
            }}
          />
          {query && (
            <button
              onClick={() => {
                search("");
                searchBox.current?.focus();
              }}
              aria-label="Clear search"
            >
              <X />
            </button>
          )}
        </div>
      </div>
      <div className="inventory">
        <section className="box list" aria-label="Packages">
          <div className="pkg-row cols">
            <button
              onClick={() => setSort(!sort)}
              aria-pressed={sort}
              title="Toggle alphabetical sorting"
            >
              Package <ArrowUpDown size={13} />
            </button>
            <span>Declared</span>
            <span>Target</span>
            <span>Update</span>
          </div>
          {list.map((p) => (
            <button
              key={key(p)}
              className="pkg-row"
              aria-pressed={selected === p}
              onClick={() => select(key(p))}
            >
              <span className="pkg-name" title={p.name}>
                <Box />
                <b>{p.name}</b>
                {countIssues(p) > 0 && <em>{countIssues(p)}</em>}
              </span>
              <code>{p.current_version}</code>
              <code>
                {p.latest_version === "unknown" ? "—" : p.latest_version}
              </code>
              <span className={"kind " + kind(p)}>
                <i className={kind(p)} />
                {kind(p)}
              </span>
              <ChevronRight size={14} />
            </button>
          ))}
          {!list.length && (
            <div className="empty">
              <Package />
              {all.length
                ? "No matches for these filters."
                : "No supported dependencies found."}
              {!!all.length && (
                <button
                  className="btn"
                  onClick={() => {
                    setFilter("All");
                    search("");
                  }}
                >
                  Clear filters
                </button>
              )}
            </div>
          )}
        </section>
        {selected && (
          <div className="box inspector">
            <div className="detailhead">
              <span className="pkgmark">
                <Package />
              </span>
              <div>
                <h2>{selected.name}</h2>
                <p>
                  {selected.ecosystem === "pip" ? "PyPI" : selected.ecosystem} ·{" "}
                  {fileName(selected.file_path)}
                </p>
              </div>
            </div>
            <div className="versions">
              <div>
                <p>Declared</p>
                <code>{selected.current_version}</code>
              </div>
              <ArrowRight />
              <div>
                <p>Target</p>
                <code>{selected.latest_version}</code>
              </div>
            </div>
            <div className="spec">
              <div>
                <FileText />
                <b>Manifest</b>
              </div>
              <code>
                {selected.file_path.startsWith(project.folder_path)
                  ? selected.file_path.slice(project.folder_path.length + 1)
                  : fileName(selected.file_path)}
              </code>
            </div>
            <div className="spec">
              <div>
                {selected.advisories_checked === false ||
                kind(selected) === "Unknown" ? (
                  <CircleHelp />
                ) : (
                  <CircleCheck />
                )}
                <b>{project.sample ? "Sample data" : "Advisory lookup"}</b>
              </div>
              {project.sample ? (
                <p>
                  Fictional packages with deterministic patches. No registry or
                  model calls.
                </p>
              ) : (
                <>
                  {selected.cves?.map((c) => (
                    <p key={c.cve_id}>
                      <a
                        href={
                          "https://osv.dev/vulnerability/" +
                          encodeURIComponent(c.cve_id)
                        }
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        {c.cve_id}
                      </a>{" "}
                      {c.summary}
                    </p>
                  ))}
                  {!countIssues(selected) && (
                    <p>
                      {selected.advisories_checked === false ||
                      selected.current_version === "unknown"
                        ? "No advisory data available."
                        : "No matching advisories reported by OSV."}
                    </p>
                  )}
                </>
              )}
            </div>
            {canUpgrade(selected) ? (
              <>
                <button
                  className="btn primary wide"
                  disabled={busy}
                  onClick={() => prepare(selected)}
                >
                  {project.sample ? "Preview update" : "Preview manifest"}{" "}
                  <ArrowRight />
                </button>
                {!project.sample && connected && (
                  <button
                    className="btn wide"
                    disabled={busy}
                    onClick={() => prepare(selected, true)}
                  >
                    Preview with AI <ArrowRight />
                  </button>
                )}
                <p className="fine">
                  {project.sample
                    ? "Review edits before writing to the sample."
                    : connected
                      ? "AI previews may send source excerpts to your provider. Manifest previews stay local."
                      : "Manifest edits only. Configure a provider for source migrations."}
                </p>
              </>
            ) : (
              <p className="fine">
                {kind(selected) === "Current"
                  ? "Already at the target version."
                  : "Check this version manually before upgrading."}
              </p>
            )}
          </div>
        )}
      </div>
    </>
  );
}
