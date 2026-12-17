// The admin dashboard. All text goes in with textContent: nothing from the server is ever
// read as HTML, and suggested thank-you phrases are text people wrote.
"use strict";

const telegram = window.Telegram && window.Telegram.WebApp;
const statusLine = document.getElementById("status");
const cards = document.getElementById("cards");
const refreshButton = document.getElementById("refresh");
const REFRESH_EVERY_MS = 60_000;
// Decisions on thank-you phrases being sent: the phrase list is not rebuilt meanwhile.
let decisionsInFlight = 0;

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

function plural(count, one, many) {
  return `${count} ${count === 1 ? one : many}`;
}

function table(headings, rows) {
  const made = element("table");
  const head = element("tr");
  headings.forEach((heading) => head.append(element("th", "", heading)));
  made.append(element("thead"), element("tbody"));
  made.tHead.append(head);
  rows.forEach((cells) => {
    const line = element("tr");
    cells.forEach((cell) => line.append(element("td", "", cell)));
    made.tBodies[0].append(line);
  });
  return made;
}

function runSummary(run) {
  const parts = [
    run.leaflets_imported
      ? `${plural(run.leaflets_imported, "new leaflet", "new leaflets")} (${run.offers_imported} offers)`
      : "No new leaflets",
    `${plural(run.lists_matched, "list", "lists")} matched`,
    run.lists_told === null ? "messages wait for noon" : `${run.lists_told} told`,
  ];
  if (run.leaflets_deleted) parts.push(`${run.leaflets_deleted} ended deleted`);
  const waiting = run.leaflets_postponed + run.lists_postponed;
  if (waiting) parts.push(`${waiting} left for later (Gemini busy)`);
  if (run.quota_exhausted) parts.push("stopped at the daily quota");
  return parts.join(" · ");
}

function renderDeals(deals) {
  const box = document.getElementById("deals");
  if (!deals.on) {
    box.replaceChildren(element("p", "empty", "Off: the server has no Gemini key."));
    return;
  }
  const parts = [];
  if (deals.overdue) {
    parts.push(
      element(
        "p",
        "bad",
        deals.runs.length
          ? "⚠️ No run has finished for over a day. Check the deals timer."
          : "⚠️ No run recorded yet.",
      ),
    );
  }
  parts.push(
    table(
      ["Store", "Leaflets", "Offers", "Lists"],
      deals.stores.map((store) => [store.name, store.leaflets, store.offers, store.lists]),
    ),
    element("p", "note", `${plural(deals.muted_items, "item", "items")} muted by members.`),
    element("h3", "", "Recent runs"),
  );
  const runs = element("ol");
  if (deals.runs.length === 0) runs.append(element("li", "empty", "None in the last 30 days."));
  deals.runs.forEach((run) => {
    const item = element("li");
    const meta = element("div", "problem-meta");
    const minutes = Math.max(1, Math.round(run.seconds / 60));
    meta.textContent = `${when(run.started_at)} · ${minutes} min`;
    item.append(meta, element("div", "", runSummary(run)));
    if (run.failure_count) {
      item.append(element("div", "bad", `⚠️ ${plural(run.failure_count, "problem", "problems")}`));
      run.failures.forEach((failure) => item.append(element("div", "failure", failure)));
    }
    runs.append(item);
  });
  parts.push(runs);
  box.replaceChildren(...parts);
}

function renderGemini(deals, health) {
  const box = document.getElementById("gemini");
  if (!deals.on) {
    box.replaceChildren(element("p", "empty", "Off: the server has no Gemini key."));
    return;
  }
  const rows = deals.keys.map((key) => [
    `#${key.number}`,
    key.job_requests,
    key.bot_requests,
    key.used_up_at
      ? `Used up ${new Date(key.used_up_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`
      : "OK",
  ]);
  const quotaTable = table(["Key", "Job", "Bot", "Today"], rows);
  quotaTable.querySelectorAll("tbody tr").forEach((line, index) => {
    if (deals.keys[index].used_up_at) line.lastChild.className = "bad";
  });
  box.replaceChildren(
    element("p", "note", `Requests on quota day ${deals.quota_day}, which starts at midnight Pacific time.`),
    quotaTable,
    element(
      "p",
      "note",
      `Job: the daily deals runs. Bot: matching when members open Deals, counted since the bot started (${ago(health.started_at)}).`,
    ),
  );
}

function waitingText(count) {
  return count === 0 ? "None waiting." : `${plural(count, "suggestion", "suggestions")} waiting.`;
}

function renderPhrases(phrases) {
  const box = document.getElementById("phrases");
  const count = element("p", "note", waitingText(phrases.waiting));
  const parts = [count];
  if (phrases.oldest.length) {
    const list = element("ol");
    phrases.oldest.forEach((phrase) => list.append(phraseItem(phrase, count)));
    parts.push(list);
  }
  if (phrases.waiting > phrases.oldest.length) {
    parts.push(element("p", "note", `The oldest ${phrases.oldest.length} are shown; tap Refresh for the next.`));
  }
  box.replaceChildren(...parts);
}

function phraseItem(phrase, count) {
  const item = element("li");
  const add = element("button", "", "✅ Add");
  const reject = element("button", "secondary", "❌ Reject");
  const outcome = element("div", "phrase-buttons");
  add.type = "button";
  reject.type = "button";
  outcome.append(add, reject);
  add.addEventListener("click", () => decide(phrase, true, outcome, count));
  reject.addEventListener("click", () => decide(phrase, false, outcome, count));
  item.append(
    element("div", "problem-meta", `Suggested ${ago(phrase.suggested_at)}`),
    element("div", "phrase-text", `«${phrase.text}»`),
    outcome,
  );
  return item;
}

async function decide(phrase, approve, outcome, count) {
  decisionsInFlight += 1;
  try {
    await sendDecision(phrase, approve, outcome, count);
  } finally {
    decisionsInFlight -= 1;
  }
}

async function sendDecision(phrase, approve, outcome, count) {
  const buttons = outcome.querySelectorAll("button");
  buttons.forEach((button) => {
    button.disabled = true;
  });
  let response;
  try {
    response = await fetch(`api/phrases/${encodeURIComponent(phrase.id)}`, {
      method: "POST",
      headers: {
        Authorization: `tma ${telegram.initData}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ approve }),
      cache: "no-store",
    });
  } catch {
    showStatus("Could not reach the bot. Is it running?", true);
    buttons.forEach((button) => {
      button.disabled = false;
    });
    return;
  }
  const body = await response.json().catch(() => ({}));
  if (response.ok) {
    const added = body.status === "APPROVED";
    outcome.replaceChildren(
      element("span", added ? "ok" : "note", added ? "✅ Added" : "❌ Rejected"),
    );
    count.textContent = waitingText(body.waiting);
    return;
  }
  if (response.status === 404 || response.status === 409) {
    // Decided in Telegram meanwhile, or gone: nothing left to decide here.
    outcome.replaceChildren(element("span", "bad", body.error || "This suggestion was already decided."));
    return;
  }
  showStatus(body.error || `The bot answered with an error (${response.status}).`, true);
  buttons.forEach((button) => {
    button.disabled = false;
  });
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

// The timer's refreshes leave the phrase list as it is: rebuilt, its rows would move up
// under the admin's finger as decided phrases drop out. Refresh rebuilds it.
async function load({ phrases = true } = {}) {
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
    if (phrases && decisionsInFlight === 0) renderPhrases(body.phrases);
    renderDeals(body.deals);
    renderGemini(body.deals, body.health);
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
refreshButton.addEventListener("click", () => load());
setInterval(() => {
  if (document.visibilityState === "visible") load({ phrases: false });
}, REFRESH_EVERY_MS);
load();
