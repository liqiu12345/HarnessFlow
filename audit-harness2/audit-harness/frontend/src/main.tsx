import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { TaskList } from "./TaskList";
import { TaskDetail } from "./TaskDetail";
import "./style.css";
function App() {
  const [expired, setExpired] = useState(false);
  useEffect(() => {
    const handler = () => setExpired(true);
    window.addEventListener("session-expired", handler);
    return () => window.removeEventListener("session-expired", handler);
  }, []);
  const match = location.pathname.match(/^\/ui\/audits\/([a-zA-Z0-9-]{1,64})$/);
  return (
    <>
      <header className="topbar">
        <a className="brand" href="/ui">
          <span className="brand-mark">[ ]</span>Audit Harness
        </a>
        <a className="nav-active" href="/ui">
          任务列表
        </a>
        <span className="instance">
          <i />
          本地实例
        </span>
      </header>
      <main>
        {expired ? (
          <div className="connection-empty">
            <h1>本地连接已失效</h1>
            <p>请在本机终端重新打开工作台，当前审计仍在后台继续。</p>
            <code>
              audit-harness ui{match ? " --audit-id " + match[1] : ""}
            </code>
            <button onClick={() => location.reload()}>
              已重新连接，刷新页面
            </button>
          </div>
        ) : match ? (
          <TaskDetail key={match[1]} id={match[1]} />
        ) : (
          <TaskList />
        )}
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
