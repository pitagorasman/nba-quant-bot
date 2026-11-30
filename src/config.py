import os
from dotenv import load_dotenv

load_dotenv()

# Credenciales (se configuran en GitHub Secrets)
ODDS_API_KEY = os.getenv("ODDS_API_KEY", "")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# Configuración del Motor Monte Carlo
N_SIMULATIONS = 10000
RECENT_GAMES_WINDOW = 15       # Ventana de juegos recientes para ponderar forma actual
HOME_COURT_ADVANTAGE = 2.6     # Puntos extra por 100 posesiones para el local (típico NBA)

# Filtros de Selección y Gestión de Capital (Bankroll)
INITIAL_BANKROLL = 1000.0      # Unidades o moneda base
MIN_EDGE = 0.04                # Ventaja mínima del 4% frente a la cuota implícita
MIN_PROB_TOTALS = 0.58         # Probabilidad mínima para Over/Under y Player Props
MIN_PROB_MONEYLINE = 0.72      # Filtro estricto para ganador directo (mercado secundario)
KELLY_FRACTION = 0.25          # Quarter-Kelly para controlar varianza
MAX_STAKE_PCT = 0.05           # Tope máximo del 5% del bankroll por apuesta

DB_PATH = "data/tracker.db"