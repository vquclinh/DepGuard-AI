import { useState } from "react";
import {
  ArrowRight,
  Check,
  ChevronDown,
  FileCode2,
  FileText,
  Loader2,
  Play,
  X,
  CircleAlert,
  CircleCheck,
  Terminal,
} from "lucide-react";
import {
  apply,
  verify,
  keyOf,
  errorText,
  type Selection,
} from "../lib/workspace";
import type { PreviewResponse, VerificationReport } from "../hooks/useDepGuard";

interface Props {
  data: PreviewResponse;
  sample: boolean;
  notices: string[];
  lock: (value: boolean) => void;
  log: (message: string, type?: "success" | "info" | "error") => void;
  onDone: (id: string, count: number) => Promise<void>;
  onClose: () => void;
}
export function Review({
  data,
  sample,
  notices,
  lock,
  log,
  onDone,
  onClose,
}: Props) {
  const [excluded, setExcluded] = useState(new Set<string>());
  const [report, setReport] = useState<VerificationReport | null>(null);
  const [running, run] = useState("");
  const [failure, setFailure] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [folded, setFolded] = useState(new Set<string>());
  const [trusted, trust] = useState(sample);
  const all = data.files.flatMap((f) =>
    f.hunks.map((h) => keyOf(f.relative_path, h.hunk_id)),
  );
  const selected = all.filter((id) => !excluded.has(id));
  const count = selected.length;
  const decisions: Selection = Object.fromEntries(
    data.files.map((file) => [
      file.relative_path,
      {
        file_decision: "partial",
        hunks: Object.fromEntries(
          file.hunks.map((h) => [
            h.hunk_id,
            excluded.has(keyOf(file.relative_path, h.hunk_id))
              ? "reject"
              : "accept",
          ]),
        ),
      },
    ]),
  );
  function change(next: Set<string>) {
    setExcluded(next);
    setReport(null);
    setConfirm(false);
    setFailure("");
  }
  function toggle(id: string) {
    const next = new Set(excluded);
    if (!next.delete(id)) next.add(id);
    change(next);
  }
  async function act(write: boolean) {
    lock(true);
    run(write ? "apply" : "check");
    setFailure("");
    try {
      if (write) {
        const result = await apply(data.session_id, decisions);
        await onDone(result.checkpoint_id ?? "", result.files_accepted.length);
      } else {
        setReport(null);
        const result = await verify(data.session_id, decisions);
        setReport(result);
        log(
          data.package + " · checks " + result.status,
          result.status === "failed" ? "error" : "info",
        );
      }
    } catch (e) {
      setFailure(errorText(e));
      log(errorText(e), "error");
    } finally {
      run("");
      lock(false);
      setConfirm(false);
    }
  }
  const failed = report?.status === "failed" || report?.status === "timeout";
  const errorLine =
    failed &&
    report.commands
      .flatMap((cmd) => [cmd.stderr, cmd.stdout])
      .join("\n")
      .split("\n")
      .find((line) => /^(E\s+)?[\w.]+(?:Error|Exception):/.test(line))
      ?.replace(/^E\s+/, "")
      .replace(/ \(.*\.py\)$/, "");
  const pass = report?.status === "passed";
  return (
    <>
      <div className="title">
        <div>
          <h1>Review changes</h1>
          <p className="reviewname">
            <b>{data.package}</b> <code>{data.from_version}</code>
            <ArrowRight size={14} />
            <code>{data.to_version}</code>
          </p>
        </div>
        <button className="btn" disabled={!!running} onClick={onClose}>
          <X />
          Discard preview
        </button>
      </div>
      {notices.map((n, i) => (
        <div key={i} className="alert">
          <CircleAlert />
          {n}
        </div>
      ))}
      <div className="review-grid">
        <section className="patches">
          <div className="subhead">
            <b>
              {data.files.length} changed{" "}
              {data.files.length === 1 ? "file" : "files"}
            </b>
            <code className="plus">+{data.summary.total_additions}</code>
            <code className="minus">−{data.summary.total_deletions}</code>
            <button
              className="link"
              disabled={!!running}
              onClick={() => change(new Set(excluded.size ? [] : all))}
            >
              {excluded.size ? "Select all" : "Deselect all"}
            </button>
          </div>
          {!data.files.length && (
            <p>
              No edits were proposed. Discard this preview to return to the
              project.
            </p>
          )}
          {data.files.map((file) => (
            <article className="box patch" key={file.relative_path}>
              <button
                className="filename"
                aria-expanded={!folded.has(file.relative_path)}
                onClick={() => {
                  const next = new Set(folded);
                  if (!next.delete(file.relative_path))
                    next.add(file.relative_path);
                  setFolded(next);
                }}
              >
                <ChevronDown />
                {file.relative_path.endsWith(".txt") ? (
                  <FileText />
                ) : (
                  <FileCode2 />
                )}
                <b>{file.relative_path}</b>
                <code className="plus">+{file.additions}</code>
                <code className="minus">−{file.deletions}</code>
              </button>
              {!folded.has(file.relative_path) &&
                file.hunks.map((h) => {
                  const id = keyOf(file.relative_path, h.hunk_id);
                  return (
                    <div
                      className={excluded.has(id) ? "excluded" : ""}
                      key={id}
                    >
                      <label className="hunk">
                        <input
                          type="checkbox"
                          aria-label={
                            "Include " +
                            file.relative_path +
                            " line " +
                            h.old_start
                          }
                          checked={!excluded.has(id)}
                          disabled={!!running}
                          onChange={() => toggle(id)}
                        />
                        <code>
                          @@ -{h.old_start},{h.old_lines} +{h.new_start},
                          {h.new_lines} @@
                        </code>
                        <span>
                          {excluded.has(id) ? "Excluded" : "Included"}
                        </span>
                      </label>
                      <div
                        className="diff"
                        tabIndex={0}
                        aria-label={"Diff for " + file.relative_path}
                      >
                        <div>
                          {h.changes.map((l, i) => (
                            <div key={i} className={l.type}>
                              <span>{l.line_number_old}</span>
                              <span>{l.line_number_new}</span>
                              <b>
                                {l.type === "addition"
                                  ? "+"
                                  : l.type === "deletion"
                                    ? "−"
                                    : " "}
                              </b>
                              <code>{l.content}</code>
                            </div>
                          ))}
                        </div>
                      </div>
                    </div>
                  );
                })}
            </article>
          ))}
        </section>
        <aside className="box checks">
          <h2>Verification</h2>
          <p>
            {count} of {all.length} changes selected
          </p>
          {sample && (
            <p className="note">
              This example uses a local library stub. Checks run real Python
              tests.
            </p>
          )}
          {!sample && (
            <label className="trust">
              <input
                type="checkbox"
                checked={trusted}
                disabled={!!running}
                onChange={(e) => {
                  trust(e.target.checked);
                  setConfirm(false);
                }}
              />
              I trust this project to run its checks on this machine.
            </label>
          )}
          {report && (
            <div className={"outcome " + report.status} role="status">
              <b>
                {pass ? <CircleCheck /> : <CircleAlert />}
                {pass
                  ? "Checks passed"
                  : failed
                    ? "Checks failed"
                    : "Checks skipped"}
              </b>
              {report.commands.length === 0 && <p>{report.message}</p>}
              {errorLine && <p className="failure-reason">{errorLine}</p>}
              {report.commands.map((cmd, i) => (
                <details key={i} open={failed && !errorLine}>
                  <summary>
                    <Terminal />
                    {cmd.name} · {cmd.status}
                  </summary>
                  <pre>
                    {[cmd.stdout, cmd.stderr]
                      .filter(Boolean)
                      .join("\n")
                      .trim()
                      .slice(-1500) || "No command output."}
                  </pre>
                </details>
              ))}
            </div>
          )}
          {failure && (
            <div className="alert" role="alert">
              {failure}
            </div>
          )}
          <button
            className="btn wide"
            disabled={!!running || !count || !trusted || confirm}
            onClick={() => void act(false)}
          >
            {running === "check" ? <Loader2 className="spin" /> : <Play />}
            {running === "check"
              ? "Checking…"
              : report
                ? "Run again"
                : "Run checks"}
          </button>
          {confirm ? (
            <div className="confirm">
              <strong>Write selected edits?</strong>
              <p>
                {sample
                  ? "This updates the temporary project."
                  : "Only selected changes will be written to your local files."}{" "}
                Undo expires after 30 minutes or a server restart.
              </p>
              <div className="actions">
                <button
                  className="btn"
                  disabled={!!running}
                  onClick={() => setConfirm(false)}
                >
                  Cancel
                </button>
                <button
                  className="btn primary"
                  disabled={!!running}
                  onClick={() => void act(true)}
                >
                  Confirm write
                </button>
              </div>
            </div>
          ) : (
            <button
              className="btn primary wide"
              disabled={!count || !!running || !trusted || failed || !report}
              onClick={() => setConfirm(true)}
            >
              <Check />
              {report?.status === "skipped"
                ? "Apply unchecked edits"
                : "Apply selected"}
            </button>
          )}
          <p className="fine">
            {failed
              ? "Revise your selection, then rerun checks."
              : !sample
                ? "Checks run in a copy with your local tools. They do not install the target versions or isolate code execution."
                : "The source stays untouched until you confirm."}
          </p>
        </aside>
      </div>
    </>
  );
}
