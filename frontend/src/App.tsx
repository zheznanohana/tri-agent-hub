import { useEffect, useState } from "react";
import CommandPalette from "./components/CommandPalette";
import Inspector from "./components/Inspector";
import LogDrawer from "./components/LogDrawer";
import Sidebar from "./components/Sidebar";
import Toolbar from "./components/Toolbar";
import TopologyCanvas from "./components/TopologyCanvas";
import { useHubStore } from "./store/useHubStore";

export default function App() {
  const bootstrap = useHubStore((s) => s.bootstrap);
  const disconnect = useHubStore((s) => s.disconnect);
  const setDirection = useHubStore((s) => s.setDirection);
  const logDrawerOpen = useHubStore((s) => s.logDrawerOpen);

  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [inspectorOpen, setInspectorOpen] = useState(true);

  useEffect(() => {
    void bootstrap();
    return () => disconnect();
  }, [bootstrap, disconnect]);

  // Global macOS keyboard shortcuts: ⌘1 LR view, ⌘2 TB view
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey)) return;
      if (e.key === "1") {
        e.preventDefault();
        setDirection("LR");
      } else if (e.key === "2") {
        e.preventDefault();
        setDirection("TB");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [setDirection]);

  const shellClass = [
    "app",
    !sidebarOpen ? "sidebar-hidden" : "",
    !inspectorOpen ? "inspector-hidden" : "",
    inspectorOpen ? "inspector-open" : "",
    !logDrawerOpen ? "log-collapsed" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div className={shellClass}>
      <Toolbar
        sidebarOpen={sidebarOpen}
        inspectorOpen={inspectorOpen}
        onToggleSidebar={() => setSidebarOpen((v) => !v)}
        onToggleInspector={() => setInspectorOpen((v) => !v)}
      />
      {sidebarOpen && <Sidebar />}
      <main className="main">
        <TopologyCanvas />
        <LogDrawer />
      </main>
      {inspectorOpen && <Inspector />}
      <CommandPalette />
    </div>
  );
}
