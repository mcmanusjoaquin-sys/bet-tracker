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
python -m bet_tracker list   # prints all saved bets, oldest first
python -m bet_tracker settle 1 won --closing-odds -160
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

- **Dashboard:** summary cards and all bets, newest first. The sport, book, and result filters apply to both.
- **Add a bet:** follows the same rules as `add`. A blank timestamp means now.
- **Settle or update a bet:** set the result and closing odds in its row, then press Save. Clearing the
  closing odds removes them. You can save closing odds while a bet is still pending.

If port 5000 is taken (on macOS, AirPlay Receiver often uses it), pick another with `--port 8000`.
The server only accepts connections from your own computer. It has no login, so don't expose it to a network.

### Settling bets

`settle <bet_id> <won|lost|push>` records a result; find the ID with `list`. `--closing-odds` is
optional. To add or correct closing odds later, run `settle` again with the same result. Leaving the
flag off keeps any closing odds already saved.

### Stats

`stats` covers all bets unless filtered with `--sport` and/or `--book` (exact names, ignoring case).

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
