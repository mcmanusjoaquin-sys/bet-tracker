# bet-tracker

Personal sports betting tracker (CLI-first, Python 3.13) for logging bets and tracking closing line value (CLV).

## Running the CLI

Requires Python 3.13. From the project root:

```bash
python3.13 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Then:

```bash
python -m bet_tracker add    # prompts for each field and saves the bet
python -m bet_tracker add --bet-type moneyline   # optional type; the line defaults to ML
python -m bet_tracker list   # prints active bets, oldest first
python -m bet_tracker settle 1 won --closing-odds -160
python -m bet_tracker fetch-closing-odds --dry-run   # preview missing closing odds; omit --dry-run to save
python -m bet_tracker auto-settle --dry-run   # preview grades for finished games; omit --dry-run to save
python -m bet_tracker edit 1     # prompts for each field, keeping current values by default
python -m bet_tracker delete 1   # asks for confirmation first
python -m bet_tracker archive 1  # hides a bet; unarchive 1 brings it back
python -m bet_tracker export     # writes bets.csv
python -m bet_tracker stats --sport Baseball --book DraftKings
python -m bet_tracker web    # serves the web UI at http://127.0.0.1:5000
```

Press Enter to accept a default shown in brackets (timestamp: now, result: `pending`).
Bets are stored in `bets.db` in the project root, which is created on first use and ignored by git.
Databases from earlier versions are upgraded automatically, keeping existing bets.

### Web UI

```bash
python -m bet_tracker web
```

Open <http://127.0.0.1:5000> in a browser, and press Ctrl+C in the terminal to stop the server. It uses
the same `bets.db` as the CLI, so you can switch between them freely.

- **Dashboard:** summary cards and active bets, newest first. The sport, book, and result filters apply to both.
  Use Show to switch between active, archived, and all bets.
- **Export CSV:** downloads `bets.csv` with the bets that match the current filters.
- **Add a bet:** choose "+ Add Bet" to open the form. It follows the same rules as `add`, but asks only for
  a date, which defaults to today. Choose a sport and league to see that day's games, then click one to
  fill in the event. Pick Other to type any sport or league, and type any event you like. Sportsbooks
  you've used before are suggested, most used first.
  - **Pick buttons** appear when the bet type is total, moneyline, or spread: choose Over or Under, or one of
    the event's two teams, and enter the number (0 for a pick'em). Moneylines and spreads need an event that
    names both teams, such as `Commanders @ Vikings`. Type manually switches back to the plain pick and line.
    The number box may show the reference total as a grey example, which isn't saved unless you type it.
  - **Line** fills itself in from a number in the pick, such as `Bengals -6.5` or `Over 44.5`, until you
    type your own.
  - **Bet type** is optional: spread, moneyline, total, player prop, or other. A moneyline with no line is
    saved as `ML`.
  - **Reference odds** appear when you choose a game that hasn't started and ESPN lists a sportsbook's odds
    for it. They are never copied into the form, and may differ from your book's.
- **Live scores:** pending bets show the game's score, final, or start time when it can be found (see below).
- **Settle or update a bet:** set the result and closing odds in its row, then press Save. Clearing the
  closing odds removes them. You can save closing odds while a bet is still pending.
- **Edit or delete a bet:** both are in the row's ⋯ menu. Edit opens a form with every field, where you can
  also set the result back to pending. Changing the date keeps the original time. Delete asks for
  confirmation first.
- **Archive or unarchive a bet:** also in the ⋯ menu; hides it from the active view, or brings it back.

If port 5000 is taken (on macOS, AirPlay Receiver often uses it), pick another with `--port 8000`.
The server only accepts connections from your own computer. It has no login, so don't expose it to a network.

### Live scores

The dashboard looks up pending bets on ESPN's public scoreboards; no API key is needed. A bet gets a score
when all of these are true:

- **League** is NBA, NFL, MLB, NHL, NCAAB, or NCAAF.
- **Date** is the day of the game, not the day you placed the bet.
- **Event** names both teams, such as `Celtics vs Knicks` or `NYK @ BOS`.

Events filled in from the add form's game list always match. Scores load after the page and are remembered for a minute; press
Refresh scores to fetch them again now (at most every 5 seconds). If nothing
matches, more than one game could match, or you're offline, no score is shown. Only the league with a date or a
game's ID is sent to ESPN, never your bets. These endpoints are unofficial, so ESPN could change them. Scores
never settle a bet on their own.

### Settling bets

`settle <bet_id> <won|lost|push>` records a result; find the ID with `list`. `--closing-odds` is
optional. To add or correct closing odds later, run `settle` again with the same result. Leaving the
flag off keeps any closing odds already saved.

### Automatic grading

Pending bets on finished games can be graded from ESPN's final score, but only when you ask:

- **Dashboard:** a graded bet shows a button such as Confirm Won; hover over it for the reason. Auto-settle
  finished settles every bet in view that has one. To use your own closing odds, enter them and settle
  the bet yourself as usual.
- **Command line:** `auto-settle --dry-run` shows what would be settled, and `auto-settle` does it. Both list
  the skipped bets with the reason. Archived bets are left out.

Only full-game totals, spreads, and moneylines are graded, and the pick must be nothing more than the market:
`Over 44.5`, `Bengals -6.5`, `Bengals PK`, or `Bengals ML`. The pick, line, and bet type must agree. Player
props, team totals, partial games, parlays, doubleheaders, shortened baseball games, and anything unclear are
skipped for you to settle. Overtime counts.

Bets are matched to games by date, so check the date when teams play each other on consecutive days.

### Automatic closing odds

Once a game has started, its closing odds are looked up on ESPN (DraftKings', or another sportsbook's if
DraftKings isn't listed) so that CLV fills itself in:

- **Dashboard:** a pending bet's empty Closing field is filled in, with a dashed border until you save or
  confirm the bet. Odds you typed or saved are never replaced.
- **Settling:** Confirm, Auto-settle finished, and `auto-settle` save the closing odds with the result. The
  `settle` command doesn't look them up.
- **Earlier bets:** `fetch-closing-odds` fills in missing closing odds, including for settled bets. Add
  `--dry-run` to preview them. Archived bets are left out.

The same bets are covered as for grading. A spread or total only gets closing odds if it closed at the line
you bet: otherwise the odds can't be compared, so the dashboard shows a note such as `Closed -7.5 (-110)` and
nothing is saved. Clear the field on bets you placed during a game, as closing odds are from before it began.

### Editing and deleting bets

`edit <bet_id>` prompts for every field. Press Enter to keep the value in brackets, choose `pending` to
reopen a settled bet, or type `none` to clear the closing odds. Nothing is saved until the last prompt
is answered, so Ctrl+C cancels the edit. The bet type isn't prompted for: change it with `--bet-type total`
(or `spread`, `moneyline`, `player_prop`, `other`), or clear it with `--bet-type none`.

`delete <bet_id>` shows the bet and asks for confirmation; add `-y` or `--yes` to skip the question.
Deleting can't be undone.

### Archiving bets

`archive <bet_id>` hides a bet from `list`, `stats`, `export`, and the dashboard while keeping it in the
database. `unarchive <bet_id>` brings it back. Archived bets don't count toward your record, profit, ROI,
or CLV unless you ask for them with one of these flags on `list`, `stats`, or `export`:

- `--include-archived`: active and archived bets together
- `--archived-only`: just the archived ones

### Exporting to CSV

```bash
python -m bet_tracker export
python -m bet_tracker export nba-wins.csv --sport Basketball --result won --include-archived
```

The file defaults to `bets.csv` in the current folder, and **an existing file is replaced**. Filter with
`--sport`, `--book`, `--result`, and the archive flags above. The file is UTF-8, oldest bet first, with
these columns:

`id,timestamp,sport,league,event,pick,book,line,american_odds,closing_odds,stake,result,profit_loss,clv_pct,archived,bet_type`

`closing_odds`, `profit_loss`, `clv_pct`, and `bet_type` are empty when they don't apply, such as profit on a pending
bet. `clv_pct` is a percentage rounded to two decimals, and `archived` is `true` or `false`.

### Stats

`stats` covers all active bets unless filtered with `--sport` and/or `--book` (exact names, ignoring case).

- **Total staked** includes pending bets; the settled portion is shown beside it.
- **ROI** is net profit divided by the settled stake (won, lost, and push), so pending bets don't affect it.
- **CLV** is `(taken decimal odds / closing decimal odds - 1) * 100`; positive means you beat the close.
  It compares prices only, so enter closing odds for the same line you bet.
- **Average CLV** is the unweighted mean across bets with closing odds.

## Running the tests

```bash
pip install -r requirements-dev.txt
pytest
```
