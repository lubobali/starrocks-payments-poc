// PennyPerfect web chat (card 9.4). Every text from the server goes in with textContent, never
// innerHTML: answers can quote merchant names, and the attack tests plant HTML in some of them.
"use strict";

const $ = (id) => document.getElementById(id);
const HEADERS = { "Content-Type": "application/json", "X-PP-Chat": "1" };

async function api(path, body) {
  const opts = body === undefined
    ? { credentials: "same-origin" }
    : { method: "POST", credentials: "same-origin", headers: HEADERS, body: JSON.stringify(body) };
  const r = await fetch(path, opts);
  let data = {};
  try { data = await r.json(); } catch (e) { /* empty body */ }
  return { ok: r.ok, status: r.status, data };
}

function show(view, who) {
  $("login-view").hidden = view !== "login";
  $("chat-view").hidden = view !== "chat";
  $("who").hidden = view !== "chat";
  if (who) {
    $("who-name").textContent = who.name;
    $("who-agent").textContent = "(" + who.agent + ")";
  }
  (view === "login" ? $("username") : $("question")).focus();
}

function bubble(cls, parts) {
  const hello = document.querySelector(".hello");
  if (hello) hello.remove();
  const div = document.createElement("div");
  div.className = "msg " + cls;
  for (const [tag, text] of parts) {
    if (!text) continue;
    const el = document.createElement(tag === "text" ? "span" : "small");
    if (tag !== "text") el.className = tag;
    el.textContent = text;
    div.appendChild(el);
  }
  $("messages").appendChild(div);
  div.scrollIntoView({ behavior: "smooth", block: "end" });
  return div;
}

const LABELS = {
  answered: "",
  refusal_trimmed: "Refused",
  fallback: "Numbers straight from the database",
  rate_limited: "Slow down",
  budget: "Too big a question",
  input_too_long: "Too long",
  error: "Not available",
};

async function ask(question) {
  bubble("me", [["text", question]]);
  const wait = bubble("ai typing", [["text", "Checking your numbers…"]]);
  $("send").disabled = true;
  try {
    const { ok, status, data } = await api("/api/ask", { question });
    wait.remove();
    if (status === 401) { show("login"); return; }
    if (!ok) { bubble("ai error", [["text", data.error || "Something went wrong."]]); return; }
    const refused = data.outcome === "refusal_trimmed" || /^i can't answer that/i.test(data.text || "");
    const cls = refused ? "refused" : data.outcome === "fallback" ? "fallback" : data.outcome === "answered" ? "" : "error";
    bubble("ai " + cls, [
      ["tag", refused ? "Refused" : LABELS[data.outcome] || ""],
      ["text", data.text],
      ["src", data.source],
      ["meta", data.seconds + " s" + (!refused && data.source && data.number_check === true ? " · numbers checked" : "")],
    ]);
  } catch (e) {
    wait.remove();
    bubble("ai error", [["text", "The server did not answer. Is make web still running?"]]);
  } finally {
    $("send").disabled = false;
    $("question").focus();
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("login-error").textContent = "";
    const { ok, data } = await api("/api/login", { username: $("username").value, password: $("password").value });
    $("password").value = "";
    if (ok) show("chat", data); else $("login-error").textContent = data.error || "Sign-in failed.";
  });
  $("logout").addEventListener("click", async () => {
    await api("/api/logout", {});
    $("messages").replaceChildren();
    location.reload();
  });
  $("ask-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const q = $("question").value.trim();
    if (!q) return;
    $("question").value = "";
    ask(q);
  });
  document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", () => ask(c.textContent)));
  const { ok, data } = await api("/api/me");
  if (ok) show("chat", data); else show("login");
});
