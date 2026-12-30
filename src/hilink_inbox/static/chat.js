"use strict";
const thread = document.getElementById("thread");
const toEnd = () => { if (thread) thread.scrollTop = thread.scrollHeight; };
toEnd();

// Keep the list and the open conversation up to date.
async function refresh(part) {
  const response = await fetch(part.dataset.part, { cache: "no-store" });
  if (response.status === 401) return location.reload();
  if (!response.ok) return;
  const html = await response.text();
  if (html === part.fresh) return;
  part.fresh = html;
  const atEnd = part.scrollHeight - part.scrollTop - part.clientHeight < 60;
  const top = part.scrollTop;
  part.innerHTML = html;
  if (part === thread && atEnd) toEnd(); else part.scrollTop = top;
}
const parts = document.querySelectorAll("[data-part]");
const tick = () => { if (!document.hidden) parts.forEach((p) => refresh(p).catch(() => {})); };
setInterval(tick, 3000);
document.addEventListener("visibilitychange", tick);

// What it will cost, asked of the server so that it is what will be sent.
const compose = document.getElementById("compose");
if (compose) {
  const { text, confirmed } = compose.elements, count = document.getElementById("count");
  const button = compose.querySelector("button");
  let timer;
  const update = async () => {
    const response = await fetch("/count", { method: "POST", body: new URLSearchParams({ text: text.value }) });
    if (response.ok) count.textContent = await response.text();
  };
  const changed = () => { clearTimeout(timer); timer = setTimeout(() => update().catch(() => {}), 250); };
  text.addEventListener("input", () => {
    changed();
    confirmed.value = ""; // the go-ahead was for the text as it was
    button.textContent = "Send";
  });
  if (text.value) changed();
  text.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); compose.requestSubmit(); }
  });
  // A double click must not send twice.
  compose.addEventListener("submit", () => { button.disabled = true; });
  addEventListener("pageshow", () => { button.disabled = false; });
}
