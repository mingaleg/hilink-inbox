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

// How much of the message still fits, counted as the server does.
const compose = document.getElementById("compose");
if (compose) {
  const limits = JSON.parse(document.getElementById("limits").textContent);
  const plain = new Set(limits.plain), double = new Set(limits.double);
  const { text } = compose.elements, count = document.getElementById("count");
  const update = () => {
    const chars = [...text.value];
    const gsm = chars.every((c) => plain.has(c) || double.has(c));
    const used = gsm ? chars.length + chars.filter((c) => double.has(c)).length : text.value.length;
    const [one, many, max] = gsm ? [160, 153, limits.gsm] : [70, 67, limits.unicode];
    const n = used <= one ? 1 : Math.ceil(used / many);
    count.textContent = used ? `${used} of ${max}, sent as ${n} message${n > 1 ? "s" : ""}` : "";
    count.classList.toggle("over", used > max);
  };
  text.addEventListener("input", update);
  update();
  text.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); compose.requestSubmit(); }
  });
  // A double click must not send twice.
  compose.addEventListener("submit", () => { compose.querySelector("button").disabled = true; });
  addEventListener("pageshow", () => { compose.querySelector("button").disabled = false; });
}
