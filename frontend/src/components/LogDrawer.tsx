import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { useHubStore } from "../store/useHubStore";
import type { LogLineEvent } from "../types/schema";

const EMPTY: LogLineEvent[] = [];
const HIT: CSSProperties = { minHeight: 28, minWidth: 28 };

function lineClass(l: LogLineEvent) {
  if (l.stream === "stderr") return "log-line is-error";
  if (l.stream === "system") return "log-line is-warn";
  return "log-line";
}

export default function LogDrawer() {
  const selectedRunId = useHubStore((s) => s.selectedRunId);
  const selectedNodeId = useHubStore((s) => s.selectedNodeId);
  const open = useHubStore((s) => s.logDrawerOpen);
  const toggleOpen = useHubStore((s) => s.toggleLogDrawer);
  const logs = useHubStore((s) => (s.selectedRunId ? s.logsByRunId[s.selectedRunId] : undefined)) ?? EMPTY;

  const [onlyNode, setOnlyNode] = useState(false);
  const [keyword, setKeyword] = useState("");
  const [follow, setFollow] = useState(true);
  const bodyRef = useRef<HTMLDivElement>(null);

  const visible = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return logs.filter(
      (l) =>
        (!onlyNode || !selectedNodeId || l.node_id === selectedNodeId) &&
        (!kw || l.text.toLowerCase().includes(kw)),
    );
  }, [logs, onlyNode, selectedNodeId, keyword]);

  useEffect(() => {
    if (open && follow && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
    }
  }, [visible, open, follow]);

  let emptyText = "";
  if (!selectedRunId) emptyText = "请先在侧栏选择一个运行以查看实时日志";
  else if (logs.length === 0) emptyText = "该运行暂无日志输出，等待 CLI 输出中…";
  else if (visible.length === 0)
    emptyText = onlyNode && selectedNodeId ? "当前节点没有匹配的日志" : "没有匹配关键字的日志";

  return (
    <section className={open ? "log-drawer" : "log-drawer is-collapsed"} aria-label="实时日志">
      <div className="log-drawer-header" style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <button
          type="button"
          style={HIT}
          aria-expanded={open}
          onClick={() => toggleOpen()}
        >
          {open ? "▾ 收起日志" : "▸ 展开日志"}
        </button>
        <span style={{ fontVariantNumeric: "tabular-nums" }}>
          {visible.length} / {logs.length} 行
        </span>
        {open && (
          <>
            <div role="group" aria-label="日志范围" style={{ display: "flex", gap: 4 }}>
              <button
                type="button"
                style={HIT}
                aria-pressed={!onlyNode}
                onClick={() => setOnlyNode(false)}
              >
                全部日志
              </button>
              <button
                type="button"
                style={HIT}
                aria-pressed={onlyNode}
                disabled={!selectedNodeId}
                title={selectedNodeId ? undefined : "请先在画布中选中节点"}
                onClick={() => setOnlyNode(true)}
              >
                仅当前节点
              </button>
            </div>
            <input
              type="search"
              value={keyword}
              placeholder="关键字过滤"
              aria-label="关键字过滤"
              style={{ ...HIT, flex: 1, minWidth: 80, maxWidth: 260 }}
              onChange={(e) => setKeyword(e.target.value)}
            />
            <label style={{ ...HIT, display: "inline-flex", alignItems: "center", gap: 4 }}>
              <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} />
              自动跟随最新
            </label>
          </>
        )}
      </div>
      {open && (
        <div className="log-drawer-body" ref={bodyRef} role="log" aria-live="polite">
          {emptyText ? (
            <div style={{ padding: "8px 4px", color: "var(--text-tertiary)", fontFamily: "var(--font-sans)" }}>
              {emptyText}
            </div>
          ) : (
            visible.map((l) => (
              <div key={`${l.seq}-${l.attempt_id ?? ""}`} className={lineClass(l)}>
                <time>{l.ts ? l.ts.slice(11, 19) : "--:--:--"}</time>
                <span className="text-tertiary" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {l.node_id || l.stream}
                </span>
                <span style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>{l.text}</span>
              </div>
            ))
          )}
        </div>
      )}
    </section>
  );
}
