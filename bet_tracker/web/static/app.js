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
  const changed = [...row.querySelectorAll(".odds, .result")].some(isChanged);
  row.querySelector(".save").classList.toggle("changed", changed);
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

async function loadScores() {
  refresh.disabled = true;
  let scores = {};
  try {
    const response = await fetch(refresh.dataset.url);
    if (response.ok) scores = (await response.json()).scores;
  } catch {
    // Offline or the server has stopped: show no scores.
  }
  for (const pill of pills) {
    const score = scores[pill.dataset.betId];
    pill.hidden = !score;
    pill.className = `pill score ${score?.state ?? ""}`;
    pill.textContent = score?.text ?? "";
    pill.title = score?.title ?? "";
  }
  refresh.disabled = false;
}

if (refresh && pills.length) {
  refresh.hidden = false;
  refresh.addEventListener("click", loadScores);
  loadScores();
}

// Add form: show the chosen sport's leagues, then that day's games to choose from.
const OTHER = "__other__";
const panel = document.querySelector(".add-bet");
if (panel) setUpGamePicker(panel);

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
    const chosen = buttons.some((button) => button.dataset.matchup.toLowerCase() === typed);
    for (const button of buttons) {
      button.hidden = !chosen && !button.title.toLowerCase().includes(typed);
      button.setAttribute("aria-pressed", button.dataset.matchup.toLowerCase() === typed);
    }
    games.hidden = buttons.every((button) => button.hidden);
  }

  function gameButton(game) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `game ${game.state}`;
    button.dataset.matchup = game.matchup;
    button.title = `${game.matchup} (${game.away}, ${game.home})`;
    const status = document.createElement("span");
    status.className = "sub";
    status.textContent = game.status;
    button.append(game.matchup, status);
    button.addEventListener("click", () => {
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
