import { useEffect, useRef, useState } from "react";
import {
  ArrowRight,
  Boxes,
  Braces,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  Clock3,
  Code2,
  Cpu,
  Folder,
  FolderOpen,
  GitPullRequest,
  Loader2,
  Network,
  Package,
  RefreshCw,
  RotateCcw,
  SlidersHorizontal,
  X,
} from "lucide-react";
import {
  browseProject,
  discardPreview,
  getProviders,
  previewUpdateStream,
  rollbackPackage,
  scanProjectStream,
  type PreviewResponse,
} from "./hooks/useDepGuard";
import {
  type Project,
  type Provider,
  example,
  sampleDiff,
  manifestDiff,
  fileName,
  errorText,
} from "./lib/workspace";
import type { PackageData } from "./lib/package";
import { Inventory } from "./components/Inventory";
import { Review } from "./components/Review";
import { IdeWorkspaceView } from "./components/IdeWorkspaceView";
import { ProjectDependencyGraph } from "./components/ProjectDependencyGraph";
import "./workspace.css";

type View =
  | "Dependencies"
  | "Review"
  | "Activity"
  | "Providers"
  | "Editor"
  | "Graph";
type Entry = {
  message: string;
  time: string;
  type: "success" | "info" | "error";
};
const nav = [
  ["Dependencies", Boxes],
  ["Review", GitPullRequest],
  ["Activity", Clock3],
  ["Graph", Network],
  ["Editor", Code2],
  ["Providers", Cpu],
] as const;

function App() {
  const [project, setProject] = useState<Project | null>(null);
  const [path, setPath] = useState("");
  const [view, setView] = useState<View>("Dependencies");
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [entries, setEntries] = useState<Entry[]>([]);
  const [preview, setPreview] = useState<PreviewResponse | null>(null);
  const [notices, setNotices] = useState<string[]>([]);
  const [undo, setUndo] = useState("");
  const [notice, setNotice] = useState("");
  const [locked, setLocked] = useState(false);
  const stop = useRef<(() => void) | undefined>();
  const folder = project?.folder_path || "";
  const packages = project?.packages || [];
  const sample = !!project?.sample;
  const name = fileName(folder);
  const log = (message: string, type: Entry["type"] = "info") =>
    setEntries((old) =>
      [
        { message, type, time: new Date().toLocaleTimeString("en-GB") },
        ...old,
      ].slice(0, 200),
    );
  function fail(e: unknown) {
    setError(errorText(e));
    log(errorText(e), "error");
    setBusy("");
  }
  function refreshProviders() {
    getProviders()
      .then((r) => setProviders(r.providers))
      .catch(() => setProviders(null));
  }
  useEffect(() => {
    refreshProviders();
    return () => stop.current?.();
  }, []);
  const connected = providers?.some((p) => p.status === "available");
  function go(to: View) {
    if (busy || locked) return;
    setError("");
    if (to === "Providers") refreshProviders();
    setView(to);
    window.scrollTo(0, 0);
  }
  function reset() {
    if (
      preview &&
      !window.confirm("Discard the pending review and close this project?")
    )
      return;
    if (preview) void discardPreview(preview.session_id).catch(() => {});
    stop.current?.();
    setProject(null);
    setEntries([]);
    setPath("");
    setPreview(null);
    setNotice("");
    setUndo("");
    go("Dependencies");
  }
  function scanned(data: Project) {
    setProject(data);
    setBusy("");
    setView("Dependencies");
    log(
      (data.sample ? "Sample scan" : "Scan") +
        " complete · " +
        data.packages.length +
        " dependencies",
      "success",
    );
  }
  async function scan(useSample = false, directory = folder || path.trim()) {
    if (busy) return;
    setError("");
    setBusy("Reading manifests…");
    if (useSample) {
      try {
        scanned(await example(directory && sample ? directory : undefined));
      } catch (e) {
        fail(e);
      }
      return;
    }
    if (!directory) {
      setBusy("");
      return;
    }
    log("Scanning " + directory);
    stop.current = scanProjectStream(
      directory,
      (data) => {
        if (data.phase === "Completed") {
          scanned(data);
          return;
        }
        setBusy(data.phase + "…");
        if (data.message) log(data.message);
      },
      fail,
    );
  }
  async function prepare(p: PackageData, withModel = false) {
    if (busy || locked || !project) return;
    if (
      preview &&
      !window.confirm(
        "Replace the pending preview? No edits have been written.",
      )
    )
      return;
    setBusy("Preparing " + p.name + "…");
    setError("");
    const warnings: string[] =
      sample || withModel
        ? []
        : [
            "Manifest only. Review source compatibility and regenerate lockfiles separately.",
          ];
    try {
      const next = sample
        ? await sampleDiff(folder, p)
        : !withModel
          ? await manifestDiff(folder, p)
          : await previewUpdateStream(folder, p, (e) => {
              if (e.message)
                log(e.message, e.success === false ? "error" : "info");
              if (e.event === "phase") setBusy(e.message);
              if (e.success === false)
                warnings.push(
                  e.message || "A source file could not be updated.",
                );
            });
      if (preview) void discardPreview(preview.session_id).catch(() => {});
      setPreview(next);
      setNotices(warnings);
      log("Preview prepared for " + p.name, "success");
      setView("Review");
      window.scrollTo(0, 0);
    } catch (e) {
      fail(e);
    } finally {
      setBusy("");
    }
  }
  async function applied(id: string, count: number) {
    setUndo(id);
    setNotice(
      "Applied " +
        count +
        " file" +
        (count === 1 ? "" : "s") +
        " to " +
        name +
        ".",
    );
    setPreview(null);
    log("Applied " + preview?.package + " · " + count + " files", "success");
    setView("Dependencies");
    window.scrollTo(0, 0);
    await scan(sample, folder);
  }
  async function revert() {
    setError("");
    try {
      setBusy("Restoring reviewed files…");
      await rollbackPackage(undo, folder);
      setUndo("");
      setNotice("Restored the previous files.");
      log("Restored files from the last review", "success");
      await scan(sample, folder);
    } catch (e) {
      fail(e);
    }
  }
  if (view === "Editor" && project)
    return (
      <div className="h-dvh">
        <IdeWorkspaceView
          folderPath={folder}
          packages={packages}
          onLog={log}
          onBack={() => {
            go("Dependencies");
            void scan(false, folder);
          }}
          onPackagesUpdated={(update) =>
            setProject({ ...project, packages: update(packages) })
          }
        />
      </div>
    );
  const report = preview && project && (
    <Review
      key={preview.session_id}
      data={preview}
      sample={sample}
      notices={notices}
      lock={setLocked}
      log={log}
      onDone={applied}
      onClose={() => {
        void discardPreview(preview.session_id).catch(() => {});
        setPreview(null);
        go("Dependencies");
      }}
    />
  );
  return (
    <div className="dg">
      <aside className="rail">
        <div className="brand">
          <img alt="" src="/mark.svg" />
          DepGuard <span>AI</span>
        </div>
        <button
          className="project-switch"
          onClick={reset}
          disabled={!project || !!busy || locked}
          title="Close project and select another"
        >
          <Folder size={16} />
          <b>{name || "No project"}</b>
          <SlidersHorizontal size={14} />
        </button>
        <nav aria-label="Project">
          {nav.map(([label, Icon], i) => (
            <div key={label}>
              {(i === 0 || i === 3 || i === 5) && (
                <div className="section-label">
                  {i === 0 ? "Workspace" : i === 3 ? "Inspect" : "Settings"}
                </div>
              )}
              <button
                aria-current={view === label ? "page" : undefined}
                disabled={
                  !!busy ||
                  locked ||
                  (label === "Review" && !preview) ||
                  (label === "Editor" && (sample || !!preview)) ||
                  (!project &&
                    !["Dependencies", "Providers", "Activity"].includes(label))
                }
                onClick={() => go(label)}
                title={
                  sample && label === "Editor"
                    ? "Open a trusted local project for the full editor"
                    : label
                }
              >
                <Icon />
                {label}
                {label === "Dependencies" && project ? (
                  <small>{packages.length}</small>
                ) : label === "Review" && preview ? (
                  <small>1</small>
                ) : null}
              </button>
            </div>
          ))}
        </nav>
        <div className="railfoot">
          {project && (
            <button onClick={reset} disabled={!!busy || locked}>
              <FolderOpen />
              Switch project
            </button>
          )}
          <div className="connection">
            <i className={providers ? "live" : ""} />
            {providers ? "Local API connected" : "API unavailable"}
          </div>
        </div>
      </aside>
      <div className="main">
        <header className="top">
          <div className="crumb">
            <Folder size={16} />
            {name || "Local workspace"}
            <ChevronRight size={14} />
            <b>{view}</b>
          </div>
          <div className="context">
            {sample ? (
              <>
                <span className="sample-label">Sample project</span>
                <span className="desk-only">Offline data</span>
              </>
            ) : (
              <>
                <Cpu size={15} />
                {connected ? "Provider configured" : "Local mode"}
              </>
            )}
          </div>
        </header>
        <main className="surface">
          {error && (
            <div className="alert" role="alert">
              <CircleAlert />
              {error}
              <button aria-label="Dismiss" onClick={() => setError("")}>
                <X />
              </button>
            </div>
          )}
          {busy && (
            <div className="status" role="status">
              <Loader2 className="spin" />
              {busy}
            </div>
          )}
          {view === "Dependencies" && !project && (
            <section className="welcome">
              <div className="art">
                <svg viewBox="0 0 440 118" aria-hidden="true">
                  <g fill="none" stroke="#7b9d98" strokeWidth="1.4">
                    <path d="M28 59h98q12 0 12-12V28q0-12 12-12h98q12 0 12 12v19q0 12 12 12h139M138 42v48q0 12 12 12h98q12 0 12-12V46M138 59h122" />
                    <path
                      strokeDasharray="4 4"
                      d="M305 59Q321 59 321 43V28q0-12 12-12h38"
                    />
                  </g>
                  {[
                    [28, 59],
                    [138, 59],
                    [260, 59],
                    [410, 59],
                    [371, 16],
                    [196, 16],
                    [196, 102],
                  ].map(([x, y]) => (
                    <circle
                      key={x + "-" + y}
                      cx={x}
                      cy={y}
                      r="5"
                      fill="white"
                      stroke="#40887b"
                      strokeWidth="2"
                    />
                  ))}
                  <rect
                    x="174"
                    y="34"
                    width="50"
                    height="50"
                    rx="12"
                    fill="#112325"
                  />
                  <image
                    href="/mark.svg"
                    x="183"
                    y="43"
                    width="32"
                    height="32"
                  />
                </svg>
              </div>
              <h1>Open a project</h1>
              <p>
                Inspect dependencies and review each change before it reaches
                your files.
              </p>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  void scan();
                }}
              >
                <label htmlFor="path">Local directory</label>
                <div className="path">
                  <input
                    id="path"
                    placeholder="/path/to/your/project"
                    value={path}
                    disabled={!!busy}
                    onChange={(e) => setPath(e.target.value)}
                  />
                  <button
                    type="button"
                    className="btn"
                    disabled={!!busy}
                    onClick={async () => {
                      try {
                        const r = await browseProject();
                        if (r.path) setPath(r.path);
                      } catch (e) {
                        fail(e);
                      }
                    }}
                  >
                    <FolderOpen />
                    Browse
                  </button>
                </div>
                <p className="muted">
                  Use a trusted project on the API host. Scanning queries OSV
                  and deps.dev with package names and versions.
                </p>
                <div className="actions">
                  <button
                    type="button"
                    className="btn"
                    disabled={!!busy}
                    onClick={() => void scan(true, "")}
                  >
                    <Braces />
                    Try sample project
                  </button>
                  <button
                    className="btn primary"
                    disabled={!path.trim() || !!busy}
                  >
                    Scan project <ArrowRight />
                  </button>
                </div>
              </form>
            </section>
          )}
          {view === "Dependencies" && project && (
            <>
              <div className="title">
                <div>
                  <h1>Dependencies</h1>
                  <p>
                    {sample
                      ? "Sample versions and migration suggestions. Changes stay in a temporary folder."
                      : folder}
                  </p>
                </div>
                <button
                  className="btn"
                  disabled={!!busy || !!preview}
                  onClick={() => void scan(sample)}
                >
                  <RefreshCw />
                  Rescan
                </button>
              </div>
              {notice && (
                <div className="status" role="status">
                  <CircleCheck />
                  {notice}
                  {undo && (
                    <button
                      className="btn"
                      disabled={!!busy || !!preview}
                      onClick={revert}
                    >
                      <RotateCcw />
                      Undo changes
                    </button>
                  )}
                  {!undo && (
                    <button aria-label="Dismiss" onClick={() => setNotice("")}>
                      <X />
                    </button>
                  )}
                </div>
              )}
              {preview && (
                <button className="status" onClick={() => go("Review")}>
                  Continue review of {preview.package}
                  <ArrowRight />
                </button>
              )}
              <Inventory
                project={project}
                prepare={prepare}
                busy={!!busy}
                connected={!!connected}
              />
            </>
          )}
          <div hidden={view !== "Review"}>{report}</div>
          {view === "Activity" && (
            <>
              <div className="title">
                <div>
                  <h1>Activity</h1>
                  <p>
                    Latest events first. This history stays in the current tab.
                  </p>
                </div>
              </div>
              <div className="box events">
                {entries.length === 0 && (
                  <p>No events yet. Open a project to start a scan.</p>
                )}
                {entries.map((e, i) => (
                  <div key={entries.length - i}>
                    <time>{e.time}</time>
                    {e.type === "error" ? (
                      <CircleAlert />
                    ) : e.type === "success" ? (
                      <CircleCheck />
                    ) : (
                      <Package />
                    )}
                    <span>{e.message}</span>
                  </div>
                ))}
              </div>
            </>
          )}
          {view === "Graph" && project && (
            <ProjectDependencyGraph
              folderPath={folder}
              onExit={() => go("Dependencies")}
            />
          )}
          {view === "Providers" && (
            <>
              <div className="title">
                <div>
                  <h1>Model providers</h1>
                  <p>
                    Configuration reported by the local API. Credentials have
                    not been tested.
                  </p>
                </div>
                <button className="btn" onClick={refreshProviders}>
                  <RefreshCw />
                  Refresh
                </button>
              </div>
              <div className="box events">
                {providers?.map((p) => (
                  <div key={p.name}>
                    <Cpu />
                    <strong>{p.name}</strong>
                    <span>{p.status.replaceAll("_", " ")}</span>
                  </div>
                )) ?? <p>Start the local API and refresh.</p>}
              </div>
              <p className="info">
                Set provider keys and enable the matching provider in the
                server’s <code>.env</code>, then restart the API. Live previews
                can send source excerpts and dependency metadata to a configured
                provider. The sample needs no keys.
              </p>
            </>
          )}
        </main>
      </div>
    </div>
  );
}
export default App;
