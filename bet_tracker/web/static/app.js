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
  setUpLineFill(panel);
  setUpPickBuilder(panel); // After the line fill, whose changes it builds on
  setUpGamePicker(panel); // Last, as it tells the builder about the event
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
    panel.dispatchEvent(new CustomEvent("matchup", { detail: { total: chosen?.dataset.total } }));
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
      if (game.odds.total) button.dataset.total = game.odds.total;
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
      const type = field("bet_type");
      const next = [...panel.querySelectorAll("#pick-builder button[aria-pressed], #pick")];
      (type.value ? next.find((control) => control.offsetParent) : type).focus();
    });
    return button;
  }

  async function loadGames() {
    const key = league.selectedOptions[0]?.dataset.games;
    const query = key && day.value ? new URLSearchParams({ league: key, date: day.value }).toString() : "";
    if (!panel.open || query === shown) return;
    shown = query;
    list.replaceChildren();
    filterGames();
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
    filterGames();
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
  filterGames();
  loadGames();
}

// Return the line named in a pick, such as "-6.5" in "Bengals -6.5", or "".
function lineFromPick(pick) {
  const text = pick.replace(/[−–]/g, "-").replace(/(\d)?\s?½/g, (_, digit) => `${digit ?? "0"}.5`);
  const total = text.match(/\b(?:over|under|o|u)\s*(\d+(?:\.\d+)?)/i);
  if (total) return total[1];
  if (/(?:^|\s)(?:pk|pick\s?'?em)(?=\s|$)/i.test(text)) return "PK";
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
  const automatic = ["", detected(), type.value === "moneyline" ? "ML" : ""];
  // On the element, so that the pick builder can reset it
  line.dataset.custom = automatic.includes(line.value) ? "" : "true";

  function fill() {
    if (!line.dataset.custom) line.value = detected();
  }
  pick.addEventListener("input", fill);
  type.addEventListener("change", () => {
    line.placeholder = type.value === "moneyline" ? "ML" : examples;
    fill();
  });
  // Clearing the line hands it back to auto-fill the next time the pick changes.
  line.addEventListener("input", () => {
    line.dataset.custom = line.value && "true";
  });
  if (type.value === "moneyline") line.placeholder = "ML";
}

// Return the two team names in an event such as "Commanders @ Vikings", or null. This
// splits events as the server does, and drops details such as "#5 " and "(Game 2)".
function teamsFromEvent(event) {
  for (const separator of [/\s*@\s*|\s+(?:vs?\.?|versus|at)\s+/i, /\s+[-–—]\s+|\s*\/\s*/]) {
    const sides = event.trim().split(separator);
    if (sides.length !== 2 || !sides.every(Boolean)) continue;
    const teams = sides.map((side) =>
      side
        .replace(/\s*(?:\([^)]*\d[^)]*\)|[,:].*|\s[-–—]\s.*)$/, "")
        .replace(/^(?:#|no\.?\s*)?\d+\s+/i, "")
        .trim(),
    );
    const differ = teams[0].toLowerCase() !== teams[1].toLowerCase();
    return teams.every(Boolean) && differ ? teams : null;
  }
  return null;
}

// Add form: build the pick and line with buttons. Both stay the fields that are
// submitted, and are shown instead whenever the buttons can't express the bet.
function setUpPickBuilder(panel) {
  const field = (name) => panel.querySelector(`[name="${name}"]`);
  const pick = field("pick");
  const line = field("line");
  const type = field("bet_type");
  const eventName = field("event");
  const builder = document.getElementById("pick-builder");
  const number = document.getElementById("builder-number");
  const status = document.getElementById("builder-status");
  const show = document.getElementById("builder-show");
  const part = (name) => builder.querySelector(`[data-part="${name}"]`);
  const PARTS = {
    total: ["side", "number"],
    moneyline: ["team"],
    spread: ["team", "sign", "number"],
  };
  const EMPTY = { side: "", team: "", sign: "", number: "" };

  let choice = { ...EMPTY };
  let teams = null;
  let manual = false; // The user asked to type
  let built = null; // The pick last written here, or null once edited by hand
  let referenceTotal = "";

  const parts = () => PARTS[type.value] ?? [];
  const available = () => parts().length > 0 && (type.value === "total" || teams !== null);

  // Return the number as it's saved, such as "6.5" for "6.50", or "" if it isn't valid.
  function cleanNumber() {
    const text = choice.number.trim().replace(/^(\d*)\s?½$/, (_, whole) => `${whole || 0}.5`);
    if (!/^(?:\d+\.?\d*|\.\d+)$/.test(text)) return "";
    const value = Number(text);
    const valid = type.value === "total" ? value > 0 && value < 1000 : value < 100;
    return valid ? String(value) : "";
  }

  // Return the pick, the line, and what's still missing, if anything.
  function build() {
    const { side, team, sign } = choice;
    const amount = cleanNumber();
    if (type.value === "moneyline") {
      return team
        ? { pick: `${team} ML`, line: "ML" }
        : { pick: "", line: "", missing: "team", message: "Choose a team" };
    }
    const isTotal = type.value === "total";
    const value = isTotal ? amount : amount === "0" ? "PK" : amount && sign && sign + amount;
    const result = { pick: `${isTotal ? side : team} ${value}`.trim(), line: value };
    if (isTotal ? !side : !team) {
      result.pick = "";
      result.missing = isTotal ? "side" : "team";
      result.message = isTotal ? "Choose Over or Under" : "Choose a team";
    } else if (!amount) {
      result.missing = "number";
      result.message = choice.number.trim()
        ? `Enter a number, such as ${isTotal ? 41.5 : 6.5}`
        : isTotal ? "Enter the total" : "Enter the spread, or 0 for a pick’em";
    } else if (!value) {
      result.missing = "sign";
      result.message = "Choose − or +";
    }
    return result;
  }

  // Return the choices that make up the current pick and line, or null if none do.
  function read() {
    const text = pick.value.trim();
    const lineText = line.value.trim();
    if (type.value === "total") {
      const match = text.match(/^(?:(o|u|over|under)\s*(\d+(?:\.\d+)?)?)?$/i);
      if (!match || !/^(?:\d+(?:\.\d+)?)?$/.test(lineText)) return null;
      const [, side, amount] = match;
      if (amount && lineText && Number(amount) !== Number(lineText)) return null;
      const name = side && (/^o/i.test(side) ? "Over" : "Under");
      return { ...EMPTY, side: name ?? "", number: amount ?? lineText };
    }
    const lower = text.toLowerCase();
    const named = teams.filter((name) => `${lower} `.startsWith(`${name.toLowerCase()} `));
    // The longer name wins, as in "Miami" and "Miami (OH)".
    const team = named.sort((a, b) => b.length - a.length)[0] ?? "";
    const rest = text.slice(team.length).trim();
    if (type.value === "moneyline") {
      return /^(?:ml|moneyline)?$/i.test(rest) && /^(?:ml)?$/i.test(lineText) ? { ...EMPTY, team } : null;
    }
    const spread = /^(?:pk|([+-]?)(\d+(?:\.\d+)?))?$/i;
    const [ours, saved] = [rest.match(spread), lineText.match(spread)];
    if (!ours || !saved) return null;
    const value = ([whole, sign, amount]) => whole && (Number(amount ?? 0) ? `${sign}${Number(amount)}` : "PK");
    if (rest && lineText && value(ours) !== value(saved)) return null;
    const [whole, sign, amount] = rest ? ours : saved;
    if (Number(amount) && !sign) return null; // Which side is unclear
    return { ...EMPTY, team, sign: sign ?? "", number: whole ? amount ?? "0" : "" };
  }

  function write() {
    const result = build();
    pick.value = built = result.pick;
    line.value = result.line;
    line.dataset.custom = "";
    status.textContent = result.message ?? `Pick: ${result.pick}`;
    status.className = "hint";
  }

  function update() {
    let usable = available() && !manual;
    if (usable && pick.value !== built) {
      // Typed by hand, or sent back by the server with an error
      const found = read();
      if (found) choice = found;
      else usable = false;
    }
    if (usable) write();
    const returnFocus = !usable && builder.contains(document.activeElement);
    builder.hidden = !usable;
    pick.closest(".field").hidden = line.closest(".field").hidden = usable;
    show.hidden = usable || !available();
    if (returnFocus) pick.focus();

    for (const name of ["side", "team", "sign"]) {
      part(name).hidden = !parts().includes(name);
    }
    number.hidden = !parts().includes("number");
    [...part("team").children].forEach((button, index) => {
      button.value = button.textContent = teams?.[index] ?? "";
    });
    for (const button of builder.querySelectorAll(".segmented button")) {
      const name = button.parentElement.dataset.part;
      button.setAttribute("aria-pressed", button.value !== "" && choice[name] === button.value);
      button.disabled = name === "sign" && cleanNumber() === "0"; // A pick'em has no side
    }
    if (number.value !== choice.number) number.value = choice.number;
    number.placeholder = type.value === "total" ? referenceTotal || "41.5" : "6.5";
    number.setAttribute("aria-label", type.value === "total" ? "Total" : "Spread");
  }

  builder.addEventListener("click", (event) => {
    const button = event.target.closest(".segmented button");
    if (!button) return;
    choice[button.parentElement.dataset.part] = button.value;
    update();
  });
  number.addEventListener("input", () => {
    choice.number = number.value;
    const signed = number.value.trim().match(/^([+\-−–])(.*)$/);
    if (signed && type.value === "spread") {
      choice.sign = signed[1] === "+" ? "+" : "-"; // Typing "-6.5" presses the button too
      choice.number = signed[2];
    }
    update();
  });
  document.getElementById("builder-hide").addEventListener("click", () => {
    manual = true;
    update();
    pick.focus();
  });
  show.addEventListener("click", () => {
    manual = false;
    if (!read()) {
      choice = { ...EMPTY };
      built = pick.value; // Start again, as the buttons can't express what was typed
    }
    update();
    builder.querySelector(".segmented:not([hidden]) button").focus();
  });
  for (const input of [pick, line]) {
    input.addEventListener("input", () => {
      built = null;
    });
  }
  type.addEventListener("change", () => {
    manual = false;
    const found = available() ? read() : null;
    if (found) {
      choice = found;
    } else if (parts().length && pick.value === built) {
      // Start again, but keep the team between a moneyline and a spread.
      choice = { ...EMPTY, team: teams ? choice.team : "" };
      write();
    }
    update();
  });
  panel.addEventListener("matchup", (event) => {
    referenceTotal = event.detail.total ?? "";
    const found = teamsFromEvent(eventName.value);
    if (String(found).toLowerCase() !== String(teams).toLowerCase()) {
      // A team chosen for another game no longer applies.
      const stale = choice.team !== "" && pick.value === built;
      choice.team = "";
      if (stale && parts().includes("team")) write();
    }
    teams = found;
    update();
  });
  // Point out what's missing before the page reloads. The server checks everything else.
  builder.closest("form").addEventListener("submit", (event) => {
    if (builder.hidden) return;
    const { missing, message } = build();
    if (!missing) return;
    event.preventDefault();
    status.textContent = `${message}.`;
    status.className = "error";
    (missing === "number" ? number : part(missing).querySelector("button")).focus();
  });
  update();
}
