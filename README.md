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
```

Press Enter to accept a default shown in brackets (timestamp: now, result: `pending`).
Bets are stored in `bets.db` in the project root, which is created on first use and ignored by git.
