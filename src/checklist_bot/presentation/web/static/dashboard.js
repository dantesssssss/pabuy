// The admin dashboard. All text goes in with textContent: nothing from the server is ever
// read as HTML.
"use strict";

const telegram = window.Telegram && window.Telegram.WebApp;
const statusLine = document.getElementById("status");
const cards = document.getElementById("cards");
const refreshButton = document.getElementById("refresh");
const REFRESH_EVERY_MS = 60_000;

function element(tag, className, text) {
  const made = document.createElement(tag);
  if (className) made.className = className;
  if (text !== undefined) made.textContent = String(text);
  return made;
}

function showStatus(message, isError) {
  statusLine.textContent = message;
  statusLine.className = isError ? "error" : "";
  statusLine.hidden = false;
}

function ago(iso) {
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 90) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 90) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 36) return `${hours} h ago`;
  return `${Math.round(hours / 24)} days ago`;
}

function when(iso) {
  return `${new Date(iso).toLocaleString()} (${ago(iso)})`;
}

function tile(label, value, note) {
  const box = element("div", "tile");
  box.append(element("div", "label", label), element("div", "value", value));
  if (note) box.append(element("div", "note", note));
  return box;
}

function renderUsage(usage) {
  const todo = usage.lists - usage.shopping_lists;
  document.getElementById("usage").replaceChildren(
    tile("Users", usage.users, `+${usage.users_joined_this_week} this week`),
    tile("Active", usage.users_active_today, `today · ${usage.users_active_this_week} this week`),
    tile("Lists", usage.lists, `🛒 ${usage.shopping_lists} · 📝 ${todo}`),
    tile("Shared lists", usage.shared_lists, `${usage.lists_changed_this_week} changed this week`),
    tile("Open items", usage.open_items),
    tile("Completed items", usage.completed_items),
  );
}

function row(list, label, value, className) {
  list.append(element("dt", "", label), element("dd", className || "", value));
}

function renderHealth(health) {
  const list = document.getElementById("health");
  list.replaceChildren();
  row(
    list,
    "Telegram",
    health.telegram ? "✅ Connected" : "⚠️ No answer from Telegram",
    health.telegram ? "ok" : "bad",
  );
  row(list, "Running since", when(health.started_at));
  const version = health.version;
  row(
    list,
    "Version",
    version ? `${version.commit} ${version.subject}`.trim() : "Unknown (not deployed by update.sh)",
  );
  if (version && version.deployed_at) row(list, "Deployed", when(version.deployed_at));
  row(list, "Memory (peak)", `${health.memory_peak_mb} MB`);
  if (health.database_mb !== null) row(list, "Database", `${health.database_mb} MB`);

  const problems = document.getElementById("problems");
  if (health.problems.length === 0) {
    problems.replaceChildren(element("li", "empty", "None since the bot started."));
    return;
  }
  problems.replaceChildren(
    ...health.problems.map((problem) => {
      const item = element("li");
      const meta = element("div", "problem-meta");
      meta.append(
        element("span", `problem-level-${problem.level}`, problem.level),
        document.createTextNode(` · ${ago(problem.at)} · ${problem.logger}`),
      );
      item.append(meta, element("div", "", problem.message));
      return item;
    }),
  );
}

async function load() {
  if (!telegram || !telegram.initData) {
    showStatus("Open the dashboard from the bot in Telegram.", true);
    return;
  }
  refreshButton.disabled = true;
  try {
    let response;
    try {
      response = await fetch("api/overview", {
        headers: { Authorization: `tma ${telegram.initData}` },
        cache: "no-store",
      });
    } catch {
      showStatus("Could not reach the bot. Is it running?", true);
      return;
    }
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      showStatus(body.error || `The bot answered with an error (${response.status}).`, true);
      cards.hidden = true;
      return;
    }
    renderUsage(body.usage);
    renderHealth(body.health);
    statusLine.hidden = true;
    cards.hidden = false;
    document.getElementById("updated").textContent =
      `Updated ${new Date().toLocaleTimeString()}. Counts only: nothing people wrote is shown.`;
  } finally {
    refreshButton.disabled = false;
  }
}

if (telegram) {
  telegram.ready();
  telegram.expand();
}
refreshButton.addEventListener("click", load);
setInterval(() => {
  if (document.visibilityState === "visible") load();
}, REFRESH_EVERY_MS);
load();
