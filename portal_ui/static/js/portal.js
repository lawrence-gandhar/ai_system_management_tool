(() => {
  const cookie = (name) => document.cookie.split("; ").find((c) => c.startsWith(name + "="))?.split("=")[1] ?? "";
  const csrfHeaders = () => ({ "X-CSRF-Token": cookie("csrf_token") });
  const text = (el, value) => { el.textContent = value; };

  document.addEventListener("htmx:configRequest", (e) => { e.detail.headers["X-CSRF-Token"] = cookie("csrf_token"); });
  document.addEventListener("htmx:responseError", (e) => {
    const flash = document.getElementById("flash");
    if (flash) flash.innerHTML = "", flash.append(Object.assign(document.createElement("p"), { className: "flash error", textContent: `Request failed (${e.detail.xhr.status})` }));
  });

  const LOG_ROW_LIMIT = 1000;
  document.addEventListener("htmx:afterRequest", (e) => {
    if (!e.detail.pathInfo.requestPath.startsWith("/portal/logs/tail")) return;
    const rows = document.querySelectorAll("#log-rows .log-row");
    for (let i = rows.length - 1; i >= LOG_ROW_LIMIT; i -= 1) rows[i].remove();
  });

  const charts = new WeakMap();
  const token = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const palette = () => [1, 2, 3, 4].map((i) => token(`--chart-${i}`));

  async function drawChart(canvas) {
    const params = new URLSearchParams();
    const form = canvas.dataset.chartFilters && document.querySelector(canvas.dataset.chartFilters);
    if (form) new FormData(form).forEach((v, k) => v && k !== "status" && params.set(k, v));
    if (form && params.has("days")) {
      params.set("start", new Date(Date.now() - Number(params.get("days")) * 864e5).toISOString());
      params.delete("days");
    }
    const response = await fetch(`${canvas.dataset.chartUrl}?${params}`, { credentials: "same-origin" });
    if (!response.ok) return;
    let data = await response.json();
    if (canvas.dataset.chartPath) data = data[canvas.dataset.chartPath];
    const series = canvas.dataset.series.split(",");
    const labelKey = canvas.dataset.chartLabel ?? "bucket";
    const labels = data.map((p) => String(p[labelKey]).slice(labelKey === "ts" ? 11 : 0, labelKey === "ts" ? 19 : 16).replace("T", " "));
    const colors = palette();
    let chart = charts.get(canvas);
    if (chart) {
      chart.data.labels = labels;
      chart.data.datasets.forEach((d, i) => { d.data = data.map((p) => p[series[i]]); d.borderColor = colors[i]; });
      chart.options.scales.x.grid.color = chart.options.scales.y.grid.color = token("--chart-grid");
      chart.update("none");
      return;
    }
    const max = canvas.dataset.chartMax ? Number(canvas.dataset.chartMax) : undefined;
    const axis = { grid: { color: token("--chart-grid") }, ticks: { color: token("--chart-text") } };
    chart = new Chart(canvas, {
      type: "line",
      data: {
        labels,
        datasets: series.map((key, i) => ({ label: key, data: data.map((p) => p[key]), borderColor: colors[i], backgroundColor: colors[i], borderWidth: 2, pointRadius: 0, tension: 0.3 })),
      },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: "index", intersect: false },
        plugins: { legend: { position: "bottom", labels: { color: token("--chart-text"), usePointStyle: true, boxWidth: 8 } } },
        scales: { x: { ...axis, ticks: { ...axis.ticks, maxTicksLimit: 8 } }, y: { ...axis, beginAtZero: true, max, ticks: { ...axis.ticks, precision: 0 } } },
      },
    });
    charts.set(canvas, chart);
    if (canvas.dataset.refresh) setInterval(() => document.body.contains(canvas) && drawChart(canvas), Number(canvas.dataset.refresh));
  }

  const formatBytes = (n) => {
    const units = ["B", "KB", "MB", "GB", "TB"];
    let i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
    return `${n.toFixed(i > 1 ? 2 : 0)} ${units[i]}`;
  };

  async function errorMessage(response) {
    const body = await response.json().catch(() => null);
    return body?.error?.message ?? `Request failed (${response.status})`;
  }

  const playground = {
    async llm(form, out) {
      const stop = form.querySelector("[data-stop]");
      const controller = new AbortController();
      stop.onclick = () => controller.abort();
      await Streaming.streamChat({
        url: "/api/v1/llm/chat", headers: csrfHeaders(), out, signal: controller.signal,
        body: { model: form.model.value, messages: [{ role: "user", content: form.prompt.value }] },
        onState: (running) => { stop.hidden = !running; },
      });
    },
    async tts(form, out) {
      const response = await fetch("/api/v1/tts", {
        method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", ...csrfHeaders() },
        body: JSON.stringify({ model: form.model.value, text: form.text.value }),
      });
      if (!response.ok) { out.hidden = true; return alert(await errorMessage(response)); }
      if (out.src) URL.revokeObjectURL(out.src);
      out.src = URL.createObjectURL(await response.blob());
      out.hidden = false;
      out.play();
    },
    async stt(form, out) {
      const file = form.recorded ?? form.file.files[0];
      if (!file) return text(out, "Choose or record an audio file first.");
      const data = new FormData();
      data.set("model", form.model.value);
      data.set("file", file, file.name || "recording.webm");
      const response = await fetch("/api/v1/stt", { method: "POST", credentials: "same-origin", headers: csrfHeaders(), body: data });
      text(out, response.ok ? (await response.json()).text : await errorMessage(response));
    },
  };

  function setupRecorder(form) {
    const button = form.querySelector("[data-record]");
    const status = form.querySelector("[data-record-status]");
    let recorder = null;
    button.addEventListener("click", async () => {
      if (recorder) return recorder.stop();
      // Browsers expose the microphone only over HTTPS or on localhost.
      if (!window.isSecureContext) return text(status, "Recording needs HTTPS. Open the portal over https:// or upload an audio file.");
      if (!navigator.mediaDevices || !window.MediaRecorder) return text(status, "This browser cannot record audio. Upload an audio file instead.");
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      } catch (error) {
        return text(status, `Microphone unavailable: ${error.message || error.name}`);
      }
      const chunks = [];
      recorder = new MediaRecorder(stream);
      recorder.ondataavailable = (e) => chunks.push(e.data);
      recorder.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        form.recorded = new File(chunks, "recording.webm", { type: recorder.mimeType.split(";")[0] || "audio/webm" });
        text(button, "Record"); text(status, "Recording ready"); recorder = null;
      };
      recorder.start();
      text(button, "Stop"); text(status, "Recording…");
    });
  }

  function setupModelForm(form) {
    const catalog = JSON.parse(form.dataset.catalog);
    const [task, provider, backend] = ["task", "provider", "backend"].map((n) => form.querySelector(`[name=${n}]`));
    const fill = (select, values) => select.replaceChildren(...values.map((v) => Object.assign(document.createElement("option"), { textContent: v })));
    const onTask = () => { fill(provider, Object.keys(catalog[task.value] ?? {})); onProvider(); };
    const onProvider = () => fill(backend, (catalog[task.value] ?? {})[provider.value] ?? []);
    const suggestions = JSON.parse(form.dataset.suggestions);
    const suggested = form.querySelector("[data-suggested]");
    const source = form.querySelector("[name=source_ref]");
    const name = form.querySelector("[name=name]");
    const onSuggestions = () => suggested.replaceChildren(
      Object.assign(document.createElement("option"), { textContent: "Custom…", value: "" }),
      ...(suggestions[task.value] ?? []).map((m, i) => Object.assign(document.createElement("option"), { textContent: `${m.name} (${m.source_ref})`, value: i })),
    );
    const repository = form.querySelector("[data-repository]");
    const result = form.parentElement.querySelector("[data-inspect-result]");
    const onSuggested = () => {
      const m = (suggestions[task.value] ?? [])[suggested.value];
      if (!m) return;
      provider.value = m.provider; onProvider(); backend.value = m.backend;
      source.value = m.source_ref ?? ""; name.value = m.name; repository.value = m.repository_url ?? "";
      inspect();
    };
    const show = (nodes) => { result.hidden = false; result.replaceChildren(...nodes); };
    const span = (content, className) => Object.assign(document.createElement("span"), { textContent: content, className });
    async function inspect() {
      if (!repository.value && !source.value) return show([span("Enter a repository URL or a reference first.", "muted")]);
      const params = new URLSearchParams({ task: task.value, provider: provider.value });
      if (source.value) params.set("source_ref", source.value);
      if (repository.value) params.set("repository_url", repository.value);
      show([span("Checking repository…", "muted")]);
      const response = await fetch(`/api/v1/admin/models/inspect?${params}`, { credentials: "same-origin" });
      if (!response.ok) return show([span(await errorMessage(response), "badge err")]);
      const info = await response.json();
      source.value = info.source_ref;
      if (info.repository_url) repository.value = info.repository_url;
      const link = Object.assign(document.createElement("a"), { href: info.repository_url ?? "#", textContent: info.repository_url ?? "none", target: "_blank", rel: "noopener noreferrer" });
      const size = info.size_bytes == null ? "size not published" : `${formatBytes(info.size_bytes)} (${info.size_bytes.toLocaleString()} bytes)`;
      show([span(`Download size: ${size}`), span(`Reference: ${info.source_ref}`), span(info.installed ? "Already on this host" : "Not on this host", info.installed ? "badge ok" : "badge"), link]);
    }
    form.querySelector("[data-inspect]").addEventListener("click", inspect);
    repository.addEventListener("change", () => {
      let host = "";
      try { host = new URL(repository.value).hostname; } catch { return; }
      const detected = host.endsWith("huggingface.co") || host === "hf.co" ? "huggingface" : host.endsWith("ollama.com") ? "ollama" : "";
      if (!detected || !catalog[task.value]?.[detected]) return;
      provider.value = detected; onProvider(); source.value = "";
    });
    task.addEventListener("change", () => { onTask(); onSuggestions(); });
    provider.addEventListener("change", onProvider);
    suggested.addEventListener("change", onSuggested);
    onTask();
    onSuggestions();
  }

  function setupKeyForm(form) {
    if (form.dataset.ready) return;
    form.dataset.ready = "1";
    const started = JSON.parse(form.dataset.started);
    const service = form.querySelector("[data-key-service]");
    const box = form.querySelector("[data-key-models]");
    const empty = form.parentElement.querySelector("[data-key-empty]");
    const submit = form.querySelector("[type=submit]");
    const render = () => {
      const models = started[service.value] ?? [];
      const legend = box.querySelector("legend");
      box.replaceChildren(legend, ...models.map((m, i) => {
        const label = Object.assign(document.createElement("label"), { className: "check" });
        const input = Object.assign(document.createElement("input"), { type: "checkbox", name: "model_ids", value: m.id, checked: models.length === 1 || i === 0 });
        label.append(input, ` ${m.name}`);
        return label;
      }));
      empty.hidden = models.length > 0;
      submit.disabled = models.length === 0;
    };
    service.addEventListener("change", render);
    render();
  }

  function init(root) {
    root.querySelectorAll("[data-key-form]").forEach(setupKeyForm);
    root.querySelectorAll("canvas[data-chart-url]").forEach((c) => !charts.has(c) && drawChart(c));
    root.querySelectorAll("[data-model-form]").forEach(setupModelForm);
    root.querySelectorAll("form[data-playground]").forEach((form) => {
      if (form.dataset.ready) return;
      form.dataset.ready = "1";
      const out = document.querySelector(`[data-output=${form.dataset.playground}]`);
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const submit = form.querySelector("[type=submit]");
        submit.disabled = true;
        try { await playground[form.dataset.playground](form, out); } finally { submit.disabled = false; }
      });
      if (form.dataset.playground === "stt") setupRecorder(form);
    });
  }

  // navigator.clipboard exists only in secure contexts; the portal may be served over plain HTTP.
  async function copyText(value) {
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(value);
    const field = Object.assign(document.createElement("textarea"), { value, readOnly: true });
    field.style.position = "fixed";
    field.style.opacity = "0";
    document.body.append(field);
    field.select();
    const copied = document.execCommand("copy");
    field.remove();
    if (!copied) throw new Error("copy blocked");
  }

  async function toggleKey(button) {
    const cell = button.closest("[data-key-cell]");
    const value = cell.querySelector("[data-key-value]");
    const copy = cell.querySelector("[data-key-copy]");
    const show = button.getAttribute("aria-pressed") !== "true";
    if (show) {
      button.disabled = true;
      try {
        const response = await fetch(cell.dataset.revealUrl, { headers: { Accept: "application/json" }, cache: "no-store" });
        if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error?.message || "could not reveal the key");
        value.textContent = (await response.json()).key;
        copy.dataset.copy = value.textContent;
      } catch (err) {
        value.textContent = err.message;
        setTimeout(() => { value.textContent = value.dataset.mask; }, 6000);
        return;
      } finally {
        button.disabled = false;
      }
    } else {
      value.textContent = value.dataset.mask;
      delete copy.dataset.copy;
    }
    copy.hidden = !show;
    text(copy, "Copy");
    button.setAttribute("aria-pressed", String(show));
    button.setAttribute("aria-label", show ? "Hide key" : "Show key");
    button.title = show ? "Hide key" : "Show key";
  }

  document.addEventListener("click", (e) => {
    const toggle = e.target.closest("[data-key-toggle]");
    if (toggle) toggleKey(toggle);
  });

  document.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-copy]");
    if (!button) return;
    try {
      await copyText(button.dataset.copy);
      text(button, "Copied");
    } catch {
      const key = button.parentElement.querySelector("code.key");
      if (key) window.getSelection().selectAllChildren(key);
      text(button, "Press Ctrl+C");
    }
  });
  document.addEventListener("change", (e) => {
    const form = e.target.closest("[data-analytics-filters]");
    if (form) document.querySelectorAll("canvas[data-chart-filters]").forEach(drawChart);
  });
  document.addEventListener("htmx:afterSwap", (e) => init(e.detail.target));
  window.addEventListener("DOMContentLoaded", () => init(document));
})();
