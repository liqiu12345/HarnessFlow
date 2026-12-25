let currentId = null;
let pollTimer = null;

async function fetchJSON(url, options) {
  const res = await fetch(url, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || data.message || res.statusText);
  return data;
}

function shortText(text, n = 48) {
  const s = (text || "").replace(/\s+/g, " ").trim();
  return s.length > n ? s.slice(0, n) + "…" : s;
}

async function loadHealth() {
  try {
    const data = await fetchJSON("/api/health");
    document.getElementById("health").textContent =
      `模型: ${data.model} · 默认执行器: ${data.executor_default} · 工作区: ${data.workspace}`;
  } catch (err) {
    document.getElementById("health").textContent = "后端未就绪: " + err.message;
  }
}

async function refreshList() {
  const data = await fetchJSON("/api/runs");
  const ul = document.getElementById("run-list");
  ul.innerHTML = "";
  if (!data.runs.length) {
    ul.innerHTML = "<li class='meta'>暂无运行记录</li>";
    return;
  }
  for (const run of data.runs) {
    const li = document.createElement("li");
    if (run.run_id === currentId || run.web_id === currentId) li.classList.add("active");
    li.innerHTML = `<div class="title">${shortText(run.requirement)}</div>
      <div class="meta">${run.status || "-"} · ${run.executor || "-"}</div>`;
    li.onclick = () => selectRun(run.run_id || run.web_id);
    ul.appendChild(li);
  }
}

async function selectRun(id) {
  currentId = id;
  await refreshList();
  await refreshDetail();
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(refreshDetail, 2500);
}

async function refreshDetail() {
  if (!currentId) return;
  try {
    const [detail, events, report] = await Promise.all([
      fetchJSON(`/api/runs/${currentId}`),
      fetchJSON(`/api/runs/${currentId}/events`),
      fetchJSON(`/api/runs/${currentId}/report`),
    ]);
    const status = detail.run || {};
    document.getElementById("status-box").textContent = JSON.stringify(
      {
        web_id: currentId,
        agent_run_id: detail.agent_run_id,
        status: status.status,
        error_message: status.error_message || detail.meta?.error_message || null,
        tasks: detail.tasks,
        path: detail.meta?.path,
      },
      null,
      2
    );
    document.getElementById("events-box").textContent = (events.events || [])
      .map((e) => `[${e.event_type}] ${e.message || ""}`)
      .join("\n") || "(暂无事件)";
    document.getElementById("report-box").textContent = report.markdown || "";
    if (detail.meta?.finished) {
      await refreshList();
    }
  } catch (err) {
    document.getElementById("status-box").textContent = err.message;
  }
}

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

document.getElementById("create-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const requirement = document.getElementById("requirement").value.trim();
  const max_tasks = Number(document.getElementById("max_tasks").value || 1);
  const executor = document.getElementById("executor").value;
  const msg = document.getElementById("create-msg");
  const btn = document.getElementById("submit-btn");
  if (!requirement) {
    msg.textContent = "请填写需求";
    return;
  }
  btn.disabled = true;
  msg.textContent = "已提交，正在后台运行...";
  try {
    const data = await fetchJSON("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ requirement, max_tasks, executor }),
    });
    msg.textContent = "已开始运行，右侧会自动刷新日志";
    await selectRun(data.run.run_id || data.run.web_id);
    await refreshList();
  } catch (err) {
    msg.textContent = "提交失败: " + err.message;
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("refresh-list").addEventListener("click", refreshList);

document.getElementById("eval-btn").addEventListener("click", async () => {
  const msg = document.getElementById("eval-msg");
  const btn = document.getElementById("eval-btn");
  btn.disabled = true;
  msg.textContent = "评测已启动...";
  try {
    const started = await fetchJSON("/api/eval/run", { method: "POST" });
    msg.textContent = started.message || "评测中";
    const timer = setInterval(async () => {
      const st = await fetchJSON("/api/eval/status");
      msg.textContent = st.state?.message || st.state?.status || "";
      if (st.latest) {
        document.getElementById("eval-box").textContent = JSON.stringify(st.latest, null, 2);
      }
      if (st.state?.status === "DONE" || st.state?.status === "FAILED") {
        clearInterval(timer);
        btn.disabled = false;
      }
    }, 2000);
  } catch (err) {
    msg.textContent = err.message;
    btn.disabled = false;
  }
});

loadHealth();
refreshList();
fetchJSON("/api/eval/status").then((st) => {
  if (st.latest) document.getElementById("eval-box").textContent = JSON.stringify(st.latest, null, 2);
}).catch(() => {});
