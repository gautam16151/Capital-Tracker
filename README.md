# Capital Tracker — Flask App

A full-stack trading capital tracker built with Flask + SQLite.

## Setup

```bash
# 1. Create a virtual environment (recommended)
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run the app
python app.py
```

Then open **http://localhost:5000** in your browser.

## Features

- **25 legs × 30 rounds** (fully configurable at setup)
- **Activation modal** — when you activate a leg, enter the stock name, buy date, qty, and price for Round 1
- **Stock entries** — add/edit/delete stock buys (name, date, qty, price, notes) on any leg at any time
- **Next capital to deploy** — always visible banner showing the next deployment amount
- **Round recording** — enter actual closing value, use target, or enter a custom gain %
- **Edit completed rounds** — corrects profit/pocketed/reinvested and cascades to next round
- **Portfolio page** — consolidated view of all stocks across all legs
- **Dark / Light theme** — toggle button, preference saved in localStorage
- **JSON export** — full plan export from the database
- **SQLite persistence** — all data stored in `instance/capital_tracker.db`

## Database

SQLite database is created automatically at `instance/capital_tracker.db` on first run.

### Models
- `Plan` — one trading plan (capital, gain%, pocket%, legs, rounds)
- `Leg` — one capital slice (status, capital, pocketed, rounds)
- `Round` — one round inside a leg (start, end, profit, pocketed, reinvested)
- `StockEntry` — a stock buy attached to a leg and optionally a round

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/plans` | List all plans |
| POST | `/api/plans` | Create new plan |
| GET | `/api/plans/<id>` | Get plan with legs |
| PATCH | `/api/plans/<id>` | Update plan settings |
| DELETE | `/api/plans/<id>` | Delete plan |
| GET | `/api/plans/<id>/export` | Full JSON export |
| GET | `/api/plans/<id>/portfolio` | Portfolio summary |
| GET | `/api/legs/<id>` | Get leg with rounds & stocks |
| POST | `/api/legs/<id>/activate` | Activate leg (+ optional stock entry) |
| POST | `/api/legs/<id>/pause` | Toggle pause |
| PATCH | `/api/legs/<id>/gain` | Override gain % |
| POST | `/api/rounds/<id>/record` | Record round result |
| PATCH | `/api/rounds/<id>` | Edit completed round |
| GET | `/api/legs/<id>/stocks` | List stock entries |
| POST | `/api/legs/<id>/stocks` | Add stock entry |
| PATCH | `/api/stocks/<id>` | Edit stock entry |
| DELETE | `/api/stocks/<id>` | Delete stock entry |
