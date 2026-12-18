"use strict";

const SERVER_STALE_S = 1.0;  // no message from the screen's server for this long = the screen itself is cut off
const $ = (id) => document.getElementById(id);

let sock = null;
let lastMsg = 0;            // performance.now() of the last message from the server
let lastRobotWall = null;   // server wall time (s) of the last robot status, for display only
let robotAge = null;        // status age (s) the server reported in its last message
let staleAfter = 0.5;
let robotKind = "zenoh";
let chatAvailable = false;
let infoNotes = [];          // notes from the info message (fixed for the connection)
let gatewayNote = null;      // live: why the gateway is not running, from each status message
let running = false;
let bubble = null;          // assistant bubble being streamed
const cards = new Map();    // tool_use id -> card element

function connect() {
  sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  sock.onmessage = (ev) => { lastMsg = performance.now(); handle(JSON.parse(ev.data)); };
  sock.onclose = () => { setRunning(false); setTimeout(connect, 1000); };
}

function send(obj) {
  if (sock && sock.readyState === WebSocket.OPEN) { sock.send(JSON.stringify(obj)); return true; }
  return false;
}

function handle(m) {
  switch (m.type) {
    case "info": return onInfo(m);
    case "status": return onStatus(m);
    case "assistant_delta": return onDelta(m.text);
    case "tool_call": return onToolCall(m);
    case "tool_result": return onToolResult(m);
    case "turn_end": bubble = null; if (m.stop_reason === "refusal") addNotice("The LLM declined this request."); return setRunning(false);
    case "error": bubble = null; addError(m.message); return setRunning(false);
    case "notice": return addNotice(m.message);
    case "reset_done": $("log").replaceChildren(); cards.clear(); return;
  }
}

function onInfo(m) {
  staleAfter = m.stale_after; robotKind = m.robot_kind;
  $("robot-addr").textContent = m.robot_kind === "zenoh" ? `robot ${m.connect}` : `robot: ${m.robot_kind} (no status link)`;
  chatAvailable = m.chat.available;
  $("chat-model").textContent = chatAvailable ? m.chat.model : "";
  infoNotes = [];
  if (!chatAvailable) infoNotes.push(m.chat.error || "Text commands are unavailable.");
  else if (m.chat.confirm_moving_tools) infoNotes.push(`Moving tools wait for your approval: ${m.chat.moving_tools.join(", ")}.`);
  if (m.link_error) infoNotes.push(m.link_error);
  showNotes();
  setRunning(running);
}

function showNotes() {
  const notes = infoNotes.concat(chatAvailable && gatewayNote ? [`${gatewayNote} It is started again on the next message.`] : []);
  $("chat-note").textContent = notes.join(" ");
  $("chat-note").hidden = notes.length === 0;
}

function pill(text, cls) { const s = document.createElement("span"); s.className = `pill ${cls}`; s.textContent = text; return s; }
function setField(id, node) { const el = $(id); el.replaceChildren(typeof node === "string" ? document.createTextNode(node) : node); }
const fmt3 = (v) => v.map((x) => x.toFixed(2).padStart(6)).join(" ");

function onStatus(m) {
  robotAge = m.age;
  const note = m.gateway ? m.gateway.note : null;
  if (note !== gatewayNote) { gatewayNote = note; showNotes(); }
  if (m.age !== null) lastRobotWall = m.server_t - m.age;
  const r = m.robot;
  setField("s-link", m.link === "ok" ? pill("ok", "ok") : m.link === "none" ? pill("no status link", "warn") : pill(m.link, "bad"));
  setField("s-age", m.age === null ? "never" : `${m.age.toFixed(2)} s ago`);
  setField("s-commanders", m.commanders > 1 ? pill(`${m.commanders}`, "bad") : `${m.commanders}`);
  setField("s-switch", m.last_switch ? `${m.last_switch.policy}, ${m.last_switch.age.toFixed(1)} s ago` : "-");
  if (r) {
    setField("s-mode", r.mode === "joystick" ? pill("joystick", "warn") : r.mode);
    setField("s-policy", r.policy);
    setField("s-stop", r.stop_level === "none" ? pill("none", "ok") : pill(r.stop_level, "bad"));
    setField("s-fallen", r.fallen ? pill("fallen", "bad") : "no");
    setField("s-switching", r.switching ? "yes" : "no");
    setField("s-settled", r.pose_settled ? "yes" : "no");
    setField("s-watchdog", r.watchdog_tripped ? pill("tripped", "bad") : "ok");
    setField("s-cmd", fmt3(r.cmd));
    setField("s-meas", fmt3(r.meas));
    setField("s-battery", r.battery_soc === null ? "unknown" : `${Math.round(r.battery_soc * 100)} %`);
  }
  const warns = [];
  if (m.commanders > 1) warns.push("More than one commander is sending heartbeats to this robot. Use one at a time (this screen or another LLM client session).");
  if (r && r.mode === "joystick") warns.push("Joystick mode: the joystick has the robot; text commands are rejected.");
  $("warnings").replaceChildren(...warns.map((t) => { const d = document.createElement("div"); d.className = "warnbox"; d.textContent = t; return d; }));
}

function checkStale() {
  const serverGone = performance.now() - lastMsg > SERVER_STALE_S * 1000;
  let lost = false, detail = "";
  if (serverGone) { lost = true; detail = "The screen lost its server."; }
  else if (robotKind === "zenoh") {
    // age from the server plus the time since its message: no clock comparison between this device and the server
    const age = robotAge === null ? null : robotAge + (performance.now() - lastMsg) / 1000;
    if (age === null || age > staleAfter) { lost = true; detail = age === null ? "No robot status received yet." : ""; }
  }
  if (lost && lastRobotWall !== null) {
    detail += ` Last robot status at ${new Date(lastRobotWall * 1000).toLocaleTimeString()}.`;
  }
  $("lost").hidden = !lost;
  $("lost-detail").textContent = detail.trim();
}
setInterval(checkStale, 200);

function addMsg(cls, text) {
  const d = document.createElement("div"); d.className = `msg ${cls}`; d.textContent = text;
  $("log").appendChild(d); $("log").scrollTop = $("log").scrollHeight; return d;
}
function addNotice(t) { addMsg("notice", t); }
function addError(t) { addMsg("error", t); }

function onDelta(text) {
  if (!bubble) bubble = addMsg("assistant", "");
  bubble.textContent += text; $("log").scrollTop = $("log").scrollHeight;
}

function onToolCall(m) {
  bubble = null;
  const card = addMsg("tool", "");
  const head = document.createElement("div");
  const name = document.createElement("span"); name.className = "name"; name.textContent = m.name;
  head.append(name, document.createTextNode(` ${JSON.stringify(m.input)}`));
  card.appendChild(head);
  if (m.needs_approval) {
    const row = document.createElement("div"); row.className = "actions";
    const yes = document.createElement("button"); yes.className = "primary"; yes.textContent = "Approve";
    const no = document.createElement("button"); no.textContent = "Decline";
    const answer = (ok) => { send({ type: "approve", id: m.id, ok }); row.replaceChildren(document.createTextNode(ok ? "approved" : "declined")); };
    yes.onclick = () => answer(true); no.onclick = () => answer(false);
    row.append(yes, no); card.appendChild(row);
  }
  cards.set(m.id, card);
}

function onToolResult(m) {
  const card = cards.get(m.id) || addMsg("tool", m.name);
  const row = card.querySelector(".actions");
  if (row && row.querySelector("button")) row.replaceChildren(document.createTextNode("no answer: declined"));
  const pre = document.createElement("pre");
  pre.className = m.is_error ? "error" : "";
  pre.textContent = typeof m.result === "string" ? m.result : JSON.stringify(m.result, null, 1);
  card.appendChild(pre); $("log").scrollTop = $("log").scrollHeight;
}

function setRunning(on) {
  running = on;
  $("send").disabled = on || !chatAvailable;
  $("input").disabled = !chatAvailable;
  $("reset").disabled = on || !chatAvailable;
}

$("form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const text = $("input").value.trim();
  if (!text) { $("form-error").textContent = "Type a command first."; $("form-error").hidden = false; return; }
  if (!send({ type: "chat", text })) { $("form-error").textContent = "Not connected to the screen's server."; $("form-error").hidden = false; return; }
  addMsg("user", text); $("input").value = ""; setRunning(true);
});
$("input").addEventListener("input", () => { $("form-error").hidden = true; });
$("reset").addEventListener("click", () => send({ type: "reset" }));

connect();
