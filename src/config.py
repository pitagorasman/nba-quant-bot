import os
from dotenv import load_dotenv

load_dotenv()

ODDS_API_KEY = os.getenv("ODDS_API_KEY", "")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

N_SIMULATIONS = 15000
RECENT_GAMES_WINDOW = 20
EWMA_DECAY = 0.88              # Factor de decaimiento exponencial por partido
HOME_COURT_ADVANTAGE = 2.5

INITIAL_BANKROLL = 1000.0
MIN_EDGE = 0.065               # Ventaja mínima del 6.5% tras calibración
MIN_PROB_TOTALS = 0.60         # Probabilidad mínima calibrada del 60%
MIN_PROB_MONEYLINE = 0.74
KELLY_FRACTION = 0.125         # Eighth-Kelly (mucho más estable ante varianza)
MAX_STAKE_PCT = 0.025          # Máximo 2.5% del bankroll por apuesta

DB_PATH = "data/tracker.db"
