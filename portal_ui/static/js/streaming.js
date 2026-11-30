(() => {
  const WORDS = [
    "Thinking", "Pondering", "Musing", "Mulling it over", "Cogitating", "Reflecting", "Brewing ideas",
    "Connecting dots", "Weighing options", "Untangling", "Contemplating", "Noodling", "Percolating",
  ];
  const reducedMotion = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

  async function* readSse(response) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split("\n\n");
      buffer = frames.pop();
      for (const frame of frames) {
        const data = frame.split("\n").find((l) => l.startsWith("data: "))?.slice(6);
        if (data && data !== "[DONE]") yield JSON.parse(data);
      }
    }
  }

  class ThinkingIndicator {
    constructor(el, words = WORDS, intervalMs = 1400) {
      this.el = el; this.words = words; this.intervalMs = intervalMs; this.timer = null; this.last = -1;
    }
    start() {
      this.el.classList.add("thinking");
      this.show();
      if (!reducedMotion()) this.timer = setInterval(() => this.show(), this.intervalMs);
    }
    show() {
      let i;
      do { i = Math.floor(Math.random() * this.words.length); } while (i === this.last && this.words.length > 1);
      this.last = i;
      this.el.textContent = this.words[i];
    }
    stop() {
      clearInterval(this.timer);
      this.timer = null;
      this.el.classList.remove("thinking");
    }
  }

  async function streamChat({ url, body, headers, out, onState = () => {}, signal }) {
    const indicator = new ThinkingIndicator(out);
    indicator.start();
    onState(true);
    let answer = "";
    const fail = (message) => { indicator.stop(); out.textContent = answer ? `${answer}\n\n[${message}]` : message; };
    try {
      const response = await fetch(url, {
        method: "POST", credentials: "same-origin", signal,
        headers: { "Content-Type": "application/json", ...headers },
        body: JSON.stringify({ ...body, stream: true }),
      });
      if (!response.ok) {
        const error = await response.json().catch(() => null);
        return fail(error?.error?.message ?? `Request failed (${response.status})`);
      }
      for await (const event of readSse(response)) {
        if (event.error) return fail(event.error.message);
        if (!event.delta) continue;
        if (!answer) indicator.stop();
        answer += event.delta;
        out.textContent = answer;
      }
      if (!answer) fail("The model returned an empty reply.");
    } catch (error) {
      fail(error.name === "AbortError" ? "Stopped." : "Connection lost. Check your connection and try again.");
    } finally {
      indicator.stop();
      onState(false);
    }
  }

  window.Streaming = { readSse, ThinkingIndicator, streamChat, WORDS };
})();
