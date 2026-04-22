const $ = (id) => document.getElementById(id);
const form = $("form");
const statusEl = $("status");
const logEl = $("log");
const doneEl = $("done");
const errorEl = $("error");
const downloadEl = $("download");
const emailedEl = $("emailed");
const submitEl = $("submit");
const forceMarkerEl = $("force_marker");

// Lock the scanned-PDF checkbox when the server was started with USE_MARKER=1
fetch("/config")
  .then((r) => r.json())
  .then((cfg) => {
    if (cfg.force_marker_locked) {
      forceMarkerEl.checked = true;
      forceMarkerEl.disabled = true;
      forceMarkerEl.parentElement.title =
        "Locked by USE_MARKER=1 in the server environment.";
    }
  })
  .catch(() => {});

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  submitEl.disabled = true;
  statusEl.hidden = false;
  logEl.textContent = "";
  doneEl.hidden = true;
  errorEl.hidden = true;

  const fd = new FormData();
  const url = $("url").value.trim();
  const file = $("file").files[0];
  if (url) fd.append("url", url);
  if (file) fd.append("file", file);
  fd.append("send_email", $("send_email").checked ? "true" : "false");
  fd.append("force_marker", forceMarkerEl.checked ? "true" : "false");

  let jobId;
  try {
    const resp = await fetch("/convert", { method: "POST", body: fd });
    const data = await resp.json();
    if (!resp.ok || data.error) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    jobId = data.job_id;
  } catch (err) {
    errorEl.hidden = false;
    errorEl.textContent = err.message;
    submitEl.disabled = false;
    return;
  }

  const es = new EventSource(`/jobs/${jobId}/stream`);
  es.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.log) {
      logEl.textContent += msg.log + "\n";
      logEl.scrollTop = logEl.scrollHeight;
    }
    if (msg.status === "done") {
      es.close();
      submitEl.disabled = false;
      doneEl.hidden = false;
      downloadEl.href = `/download/${jobId}`;
      downloadEl.download = msg.result.epub_name;
      emailedEl.textContent = msg.result.emailed_to
        ? ` — emailed to ${msg.result.emailed_to} ✓`
        : "";
    }
    if (msg.status === "error") {
      es.close();
      submitEl.disabled = false;
      errorEl.hidden = false;
      errorEl.textContent = msg.error;
    }
  };
  es.onerror = () => {
    es.close();
    submitEl.disabled = false;
  };
});
