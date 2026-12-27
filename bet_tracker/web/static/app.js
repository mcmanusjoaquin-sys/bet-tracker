"use strict";

// Highlight a row's Save button while it has unsaved changes.
function isChanged(control) {
  return control.matches("select")
    ? [...control.options].some((option) => option.selected !== option.defaultSelected)
    : control.value !== control.defaultValue;
}
document.addEventListener("input", (event) => {
  const row = event.target.closest(".bet");
  if (!row) return;
  if (event.target.matches(".odds")) {
    event.target.dataset.touched = "true"; // Never fill it in again
    event.target.classList.remove("suggested");
  }
  const changed = [...row.querySelectorAll(".odds, .result")].some(isChanged);
  row.querySelector(".save").classList.toggle("changed", changed);
  // Settling reloads the page, which would lose what was typed here.
  const confirm = row.querySelector(".grade button");
  if (confirm) confirm.disabled = changed;
  const batch = document.querySelector("#auto-settle button");
  if (batch) batch.disabled = document.querySelector(".save.changed") !== null;
});

// Close an open row menu on an outside click or Escape.
function closeMenus(except) {
  for (const menu of document.querySelectorAll(".menu[open]")) {
    if (menu !== except) menu.open = false;
  }
}
document.addEventListener("click", (event) => closeMenus(event.target.closest(".menu")));
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeMenus();
});

// Load live scores after the page, so a slow or missing network never holds it up.
const pills = document.querySelectorAll(".score");
const refresh = document.getElementById("refresh-scores");

// Offer a suggested result, returning whether there is one. Only a click settles it.
function showGrade(form, grade) {
  form.hidden = !grade;
  if (!grade) return false;
  const button = form.querySelector("button");
  button.className = `pill ${grade.result}`;
  button.value = grade.result;
  button.textContent = `Confirm ${grade.result[0].toUpperCase()}${grade.result.slice(1)}`;
  button.title = grade.reason;
  return true;
}

// Fill in a blank closing field, or note where the line closed if it moved.
function showClosing(row, closing) {
  const input = row.querySelector(".odds");
  const note = row.querySelector(".closing-note");
  note.hidden = !closing?.note;
  note.textContent = closing?.note ?? "";
  note.title = closing?.note ? `${closing.provider} via ESPN. Not saved, as the line moved.` : "";
  const suggested = input.classList.contains("suggested");
  if (!closing?.odds || input.dataset.touched || (input.value && !suggested)) return;
  // As the default value too, this doesn't count as an unsaved change by the user.
  input.value = input.defaultValue = `${closing.odds > 0 ? "+" : ""}${closing.odds}`;
  input.classList.add("suggested");
  input.title = `${closing.provider} closing odds via ESPN. Saved when you save or confirm.`;
}

async function loadScores({ fresh = false } = {}) {
  const label = refresh.textContent;
  refresh.style.minWidth = `${refresh.offsetWidth}px`;
  refresh.disabled = true;
  refresh.textContent = "Refreshing…";
  const url = new URL(refresh.dataset.url, location.href);
  if (fresh) url.searchParams.set("refresh", "1");
  // Keep the label up long enough to be seen.
  const shown = new Promise((resolve) => setTimeout(resolve, fresh ? 500 : 0));
  let scores = null;
  try {
    const response = await fetch(url);
    if (response.ok) scores = (await response.json()).scores;
  } catch {
    // The server has stopped: leave the page as it is.
  }
  await shown;
  if (scores) showScores(scores);
  refresh.textContent = label;
  refresh.disabled = false;
}

function showScores(scores) {
  let graded = 0;
  for (const pill of pills) {
    const score = scores[pill.dataset.betId];
    pill.hidden = !score;
    pill.className = `pill score ${score?.state ?? ""}`;
    pill.textContent = score?.text ?? "";
    pill.title = score?.title ?? "";
    const row = pill.closest(".bet");
    graded += showGrade(row.querySelector(".grade"), score?.grade);
    showClosing(row, score?.closing);
  }
  document.getElementById("auto-settle-count").textContent = graded;
  document.getElementById("auto-settle").hidden = !graded;
}

if (refresh && pills.length) {
  refresh.hidden = false;
  refresh.addEventListener("click", () => loadScores({ fresh: true }));
  loadScores();
}

// Add form: show the chosen sport's leagues, then that day's games to choose from.
const OTHER = "__other__";
const panel = document.querySelector(".add-bet");
if (panel) {
  setUpGamePicker(panel);
  setUpLineFill(panel);
}

function setUpGamePicker(panel) {
  const field = (name) => panel.querySelector(`[name="${name}"]`);
  const sport = field("sport");
  const league = field("league");
  const day = field("timestamp");
  const eventName = field("event");
  const games = document.getElementById("games");
  const list = games.querySelector(".games");
  const leagueGroups = [...league.querySelectorAll("optgroup")];
  let filled = ""; // The event last filled in by choosing a game
  let clicked = null; // The game button last chosen, as a doubleheader has two alike
  const reference = document.getElementById("odds-reference");
  let shown = ""; // The league and date being shown or loaded

  function showLeagues() {
    for (const group of leagueGroups) {
      if (!sport.value || group.label === sport.value) league.lastElementChild.before(group);
      else group.remove();
    }
    if (sport.value === OTHER) {
      league.value = OTHER;
    } else if (sport.value && !league.value) {
      const leagues = league.querySelectorAll("optgroup option");
      if (leagues.length === 1) leagues[0].selected = true;
    }
  }

  function filterGames() {
    const typed = eventName.value.trim().toLowerCase();
    const buttons = [...list.children];
    const matches = buttons.filter((button) => button.dataset.matchup.toLowerCase() === typed);
    const chosen = matches.includes(clicked) ? clicked : matches[0];
    for (const button of buttons) {
      button.hidden = !chosen && !button.title.toLowerCase().includes(typed);
      button.setAttribute("aria-pressed", button === chosen);
    }
    showOdds(chosen);
    games.hidden = buttons.every((button) => button.hidden);
  }

  // Odds are only ever shown for reference, never copied into the form.
  function showOdds(button) {
    reference.hidden = !button?.dataset.odds;
    reference.replaceChildren();
    if (reference.hidden) return;
    const values = document.createElement("strong");
    values.textContent = button.dataset.odds;
    reference.append(`Reference (${button.dataset.provider} via ESPN): `, values);
  }

  function gameButton(game) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `game ${game.state}`;
    button.dataset.matchup = game.matchup;
    if (game.odds) {
      button.dataset.odds = game.odds.text;
      button.dataset.provider = game.odds.provider;
    }
    button.title = `${game.matchup} (${game.away}, ${game.home})`;
    const status = document.createElement("span");
    status.className = "sub";
    status.textContent = game.status;
    button.append(game.matchup, status);
    button.addEventListener("click", () => {
      clicked = button;
      filled = eventName.value = game.matchup;
      filterGames();
      field("pick").focus();
    });
    return button;
  }

  async function loadGames() {
    const key = league.selectedOptions[0]?.dataset.games;
    const query = key && day.value ? new URLSearchParams({ league: key, date: day.value }).toString() : "";
    if (!panel.open || query === shown) return;
    shown = query;
    list.replaceChildren();
    games.hidden = true;
    if (!query) return;
    let found = [];
    try {
      const response = await fetch(`${games.dataset.url}?${query}`);
      if (response.ok) found = (await response.json()).games;
    } catch {
      // Offline or the server has stopped: the event can still be typed.
    }
    if (query !== shown) return; // A newer choice replaced this one
    if (!found.length) shown = ""; // Look again next time, in case of a failure
    // After a date change, drop a chosen event that isn't on the new date: it would
    // hide every game that is.
    const listed = found.some((game) => game.matchup === filled);
    if (found.length && !listed && filled && eventName.value === filled) {
      filled = eventName.value = "";
    }
    list.replaceChildren(...found.map(gameButton));
    filterGames();
  }

  function leagueChanged() {
    // An event filled in for the previous league no longer applies.
    if (filled && eventName.value === filled) eventName.value = "";
    filled = "";
    loadGames();
  }

  sport.addEventListener("change", () => {
    showLeagues();
    leagueChanged();
  });
  league.addEventListener("change", () => {
    if (!sport.value && league.value && league.value !== OTHER) {
      sport.value = league.selectedOptions[0].parentElement.label;
      showLeagues();
    }
    leagueChanged();
  });
  day.addEventListener("change", loadGames);
  eventName.addEventListener("input", filterGames);
  panel.addEventListener("toggle", loadGames);
  showLeagues();
  loadGames();
}

// Return the line named in a pick, such as "-6.5" in "Bengals -6.5", or "".
function lineFromPick(pick) {
  const text = pick.replace(/[−–]/g, "-").replace(/(\d)?\s?½/g, (_, digit) => `${digit ?? "0"}.5`);
  const total = text.match(/\b(?:over|under|o|u)\s*(\d+(?:\.\d+)?)/i);
  if (total) return total[1];
  // Signed numbers of 100 or more are odds, not lines.
  for (const [, number] of text.matchAll(/(?:^|[\s(])([+-]\d*\.?\d+)(?![\d-])/g)) {
    if (Math.abs(number) < 100) return number;
  }
  // A bare whole number could be anything ("Game 2"), so it needs a decimal or a "+".
  return text.match(/(?:^|\s)(\d+\.\d+|\d+\+)(?=\s|$)/)?.[1] ?? "";
}

// Add form: keep the line in step with the pick until the user types their own.
function setUpLineFill(panel) {
  const field = (name) => panel.querySelector(`[name="${name}"]`);
  const pick = field("pick");
  const line = field("line");
  const type = field("bet_type");
  const examples = line.placeholder;
  const detected = () => (type.value === "moneyline" ? "" : lineFromPick(pick.value));
  let custom = line.value !== "" && line.value !== detected();

  function fill() {
    if (!custom) line.value = detected();
  }
  pick.addEventListener("input", fill);
  type.addEventListener("change", () => {
    line.placeholder = type.value === "moneyline" ? "ML" : examples;
    fill();
  });
  // Clearing the line hands it back to auto-fill the next time the pick changes.
  line.addEventListener("input", () => {
    custom = line.value !== "";
  });
  if (type.value === "moneyline") line.placeholder = "ML";
}
