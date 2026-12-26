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
