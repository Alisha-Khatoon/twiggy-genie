"use strict";
const $ = (id) => document.getElementById(id);
let token = null, me = null, signingUp = false, busy = false, speakReplies = false, tracking = null;
try { token = localStorage.getItem("token"); } catch { /* private mode: stay logged in for this tab only */ }

/* Build elements with textContent only. Restaurant names are untrusted, so never use innerHTML. */
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function saveToken(value) {
  token = value;
  try { value ? localStorage.setItem("token", value) : localStorage.removeItem("token"); } catch { /* ignore */ }
}

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(token && { Authorization: `Bearer ${token}` }) };
  const res = await fetch(`/api${path}`, { ...options, headers, body: options.body && JSON.stringify(options.body) });
  if (res.ok) return res;
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && me) logout();
  const invalid = data.detail?.[0] && `${data.detail[0].loc.at(-1)}: ${data.detail[0].msg}`;
  throw new Error(data.error?.message || invalid || "Something went wrong. Please try again.");
}
const getJson = async (path, options) => (await api(path, options)).json();

/* Read a server-sent event stream. EventSource cannot send the Authorization header, fetch can. */
async function readEvents(res, onEvent) {
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const parts = buffer.split("\n\n");
    buffer = parts.pop();
    for (const part of parts) if (part.startsWith("data: ")) onEvent(JSON.parse(part.slice(6)));
  }
}

/* ---------- Accounts and profile ---------- */
const profileFields = () => $("profile-template").content.cloneNode(true);
$("signup-fields").append(profileFields());
$("profile-fields").append(profileFields());

function readForm(form) {
  const data = Object.fromEntries(new FormData(form));
  data.allergens = new FormData(form).getAll("allergens");
  data.budget = Number(data.budget);
  return data;
}

function setSignup(on) {
  signingUp = on;
  $("signup-fields").hidden = !on;
  $("auth-submit").textContent = on ? "Create account" : "Log in";
  $("auth-switch").textContent = on ? "Already have an account? Log in" : "New here? Create an account";
  $("auth-form").password.autocomplete = on ? "new-password" : "current-password";
}
$("auth-switch").onclick = () => setSignup(!signingUp);

$("auth-form").onsubmit = async (e) => {
  e.preventDefault();
  $("auth-error").textContent = "";
  $("auth-submit").disabled = true;
  try {
    const { token: t, user } = await getJson(signingUp ? "/auth/signup" : "/auth/login", { method: "POST", body: readForm(e.target) });
    saveToken(t);
    e.target.reset();
    start(user);
  } catch (err) { $("auth-error").textContent = err.message; }
  $("auth-submit").disabled = false;
};

function logout() {
  tracking?.abort();
  saveToken(null);
  me = null;
  $("app").hidden = true;
  $("auth").hidden = false;
}
$("logout").onclick = logout;

function showWho() {
  const diet = { nonveg: "Non-veg", eggetarian: "Eggetarian", veg: "Veg", jain: "Jain" }[me.diet];
  const avoid = me.allergens.length ? `, no ${me.allergens.join(", ").replaceAll("_", " ")}` : "";
  $("who").textContent = `${me.city}, ${diet}${avoid}`;
}

$("open-profile").onclick = () => {
  const form = $("profile-form");
  for (const key of ["name", "city", "address", "diet", "budget"]) form.elements[key].value = me[key];
  for (const box of form.querySelectorAll("[name=allergens]")) box.checked = me.allergens.includes(box.value);
  $("mcp-url").textContent = `${location.origin}/mcp`;
  $("profile").showModal();
};
$("close-profile").onclick = () => $("profile").close();
$("profile-form").onsubmit = async (e) => {
  e.preventDefault();
  try {
    me = await getJson("/me", { method: "PUT", body: readForm(e.target) });
    showWho();
    $("profile").close();
  } catch (err) { $("profile-error").textContent = err.message; }
};
$("copy-token").onclick = async (e) => {
  const button = e.currentTarget;
  try {
    const data = await getJson("/mcp-token", { method: "POST" });
    await navigator.clipboard.writeText(data.token);
    button.textContent = "Copied. Keep it private.";
  } catch { button.textContent = "Couldn't copy. Try again."; }
  setTimeout(() => { button.textContent = "Copy a 30-day token"; }, 3000);
};

/* ---------- Cart and order panel ---------- */
const line = (item) => el("div", { className: "line" }, el("span", { textContent: `${item.quantity} × ${item.name}` }), el("b", { textContent: `₹${item.line_total}` }));
const total = (sum) => el("div", { className: "total" }, el("span", { textContent: "Total" }), el("span", { textContent: `₹${sum}` }));

async function refreshCart() {
  const cart = await getJson("/cart");
  if (!cart.items.length) return $("cart").replaceChildren(el("p", { className: "muted", textContent: "Nothing here yet." }));
  $("cart").replaceChildren(el("p", { className: "muted", textContent: `${cart.restaurant_name}, about ${cart.eta_minutes} min` }), ...cart.items.map(line), total(cart.total));
}

const STEPS = { PLACED: "Placed", ACCEPTED: "Accepted", PREPARING: "Preparing", OUT_FOR_DELIVERY: "Out for delivery", DELIVERED: "Delivered" };
function showOrder(order) {
  if (!order) return $("order").replaceChildren(el("p", { className: "muted", textContent: "No orders yet." }));
  const reached = order.history.map((h) => h.status);
  const steps = order.status === "CANCELLED" ? [el("li", { textContent: "Cancelled" })]
    : Object.entries(STEPS).map(([key, label]) => el("li", { textContent: label, className: reached.includes(key) ? "done" : "" }));
  const parts = [el("p", { className: "muted", textContent: order.restaurant_name }), ...order.items.map(line), total(order.total), el("ul", { className: "steps" }, ...steps)];
  if (["PLACED", "ACCEPTED"].includes(order.status)) {
    const button = el("button", { textContent: "Cancel order" });
    button.onclick = async () => {
      button.disabled = true;
      try { showOrder(await getJson(`/orders/${order.order_id}/cancel`, { method: "POST" })); }
      catch (err) { addMessage("error", err.message); }
    };
    parts.push(button);
  }
  $("order").replaceChildren(...parts);
}

/* The server pushes each status change; it appears in the panel and in the chat. */
async function track(order) {
  tracking?.abort();
  const control = tracking = new AbortController();
  let last = order.status;
  showOrder(order);
  try {
    const res = await api(`/orders/${order.order_id}/events`, { signal: control.signal });
    await readEvents(res, ({ order: now }) => {
      showOrder(now);
      if (now.status !== last) addMessage("status", `${now.restaurant_name}: ${STEPS[now.status] || "Cancelled"}`);
      last = now.status;
    });
  } catch { /* stream closed: reloading the page resumes it */ }
}

/* ---------- Chat ---------- */
function addMessage(kind, text = "") {
  const node = el("div", { className: kind === "status" ? "status" : `msg ${kind}`, textContent: text });
  return append(node);
}
function append(node) {
  $("messages").append(node);
  $("messages").scrollTop = $("messages").scrollHeight;
  return node;
}

function welcome() {
  const examples = ["Something spicy under ₹300 in 30 minutes", "A light Jain lunch", "Kuch meetha, 200 ke andar"];
  $("messages").replaceChildren();
  addMessage("genie", "Hi! What do you feel like eating?");
  append(el("div", { className: "examples" }, ...examples.map((text) => el("button", { textContent: text, onclick: () => send(text) }))));
}

function traceItem(e) {
  const args = Object.entries(e.args).filter(([, v]) => v !== null && v !== "" && !(Array.isArray(v) && !v.length)).map(([k, v]) => `${k}: ${v}`).join(", ");
  return el("li", { className: e.ok ? "" : "bad" }, el("code", { textContent: e.name }), ` ${args ? `(${args}) ` : ""}→ ${e.result} · ${e.ms} ms`);
}

async function send(text) {
  text = text.trim();
  if (!text || busy) return;
  busy = $("send").disabled = true;
  document.querySelectorAll(".confirm, .examples").forEach((n) => n.remove());
  addMessage("user", text);
  $("chat-input").value = "";
  const thinking = addMessage("muted", "Genie is thinking…");
  let bubble = null, trace = null, spoken = "";
  try {
    const res = await api("/chat", { method: "POST", body: { message: text } });
    await readEvents(res, (e) => {
      thinking.remove();
      if (e.type === "tool") {
        if (!trace) {
          trace = append(el("details", { className: "trace", open: true }, el("summary"), el("ul")));
          bubble = null;
        }
        trace.lastChild.append(traceItem(e));
        const n = trace.lastChild.children.length;
        trace.firstChild.textContent = `${n} tool call${n > 1 ? "s" : ""}`;
        if (e.name === "add_to_cart") refreshCart();
      } else if (e.type === "text") {
        bubble ||= addMessage("genie");
        bubble.textContent = (bubble.textContent + e.delta).trimStart();
        spoken += e.delta;
        $("messages").scrollTop = $("messages").scrollHeight;
      } else if (e.type === "preview") {
        trace?.removeAttribute("open");
      } else if (e.type === "order") {
        track(e.order);
      } else if (e.type === "error") {
        addMessage("error", e.message);
      } else if (e.type === "done" && /reply yes/i.test(spoken)) {
        append(el("div", { className: "confirm" }, el("button", { className: "primary", textContent: "Yes, order it", onclick: () => send("yes") })));
      }
    });
    if (speakReplies && spoken) speechSynthesis.speak(new SpeechSynthesisUtterance(spoken.replaceAll("₹", "rupees ")));
  } catch (err) { addMessage("error", err.message); }
  thinking.remove();
  busy = $("send").disabled = speakReplies = false;
  refreshCart().catch(() => {});
  $("chat-input").focus();
}
$("chat-form").onsubmit = (e) => { e.preventDefault(); send($("chat-input").value); };
$("new-chat").onclick = async () => {
  if (busy) return;
  await api("/chat/reset", { method: "POST" });
  await api("/cart", { method: "DELETE" });
  welcome();
  refreshCart();
};

/* ---------- Voice: speak the order, and Genie speaks its reply ---------- */
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
if (Recognition) {
  const recognition = new Recognition();
  recognition.lang = "en-IN";
  recognition.onresult = (e) => { speakReplies = true; send(e.results[0][0].transcript); };
  recognition.onend = () => $("mic").classList.remove("on");
  recognition.onerror = (e) => { if (e.error === "not-allowed") addMessage("error", "Allow the microphone to speak your order."); };
  $("mic").hidden = false;
  $("mic").onclick = () => {
    if (busy) return;
    speechSynthesis.cancel();
    $("mic").classList.add("on");
    try { recognition.start(); } catch { recognition.stop(); }
  };
}

/* ---------- Start ---------- */
async function start(user) {
  me = user;
  $("auth").hidden = true;
  $("app").hidden = false;
  showWho();
  welcome();
  refreshCart();
  const [latest] = await getJson("/orders");
  if (latest && !["DELIVERED", "CANCELLED"].includes(latest.status)) track(latest); else showOrder(latest);
}
(async () => {
  if (token) {
    try { return start(await getJson("/me")); } catch { saveToken(null); }
  }
  $("auth").hidden = false;
})();
