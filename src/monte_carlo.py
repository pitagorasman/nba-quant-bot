import numpy as np
from src.config import N_SIMULATIONS, HOME_COURT_ADVANTAGE, KELLY_FRACTION, MAX_STAKE_PCT

class NBAMonteCarloEngine:
    def __init__(self, n_sims: int = N_SIMULATIONS, seed: int | None = None):
        self.n_sims = n_sims
        self.rng = np.random.default_rng(seed)

    @staticmethod
    def fit_ridge_ratings(game_records: list[dict], teams: list[str], alpha: float = 8.0) -> dict:
        """
        Ajusta una Regresión Lineal Ridge sobre todos los partidos históricos de ESPN
        para obtener ratings ofensivos/defensivos limpios de cada equipo y ventaja de localía.
        """
        if len(game_records) < 20:
            return {}

        team_idx = {t: i for i, t in enumerate(teams)}
        n_teams = len(teams)
        # Columnas: [ORtg_0..N-1, DRtg_0..N-1, HomeAdv]
        X = []
        y = []

        for g in game_records:
            h, a = g["home"], g["away"]
            if h not in team_idx or a not in team_idx:
                continue
            # Fila ofensiva local vs defensiva visitante
            row_h = np.zeros(2 * n_teams + 1)
            row_h[team_idx[h]] = 1.0
            row_h[n_teams + team_idx[a]] = 1.0
            row_h[-1] = 1.0
            X.append(row_h)
            y.append(g["home_ortg"])

            # Fila ofensiva visitante vs defensiva local
            row_a = np.zeros(2 * n_teams + 1)
            row_a[team_idx[a]] = 1.0
            row_a[n_teams + team_idx[h]] = 1.0
            X.append(row_a)
            y.append(g["away_ortg"])

        X = np.array(X)
        y = np.array(y)
        mean_y = np.mean(y)
        y_centered = y - mean_y

        # Solución cerrada de Ridge: (X^T X + alpha * I)^-1 X^T y
        reg_matrix = alpha * np.eye(X.shape[1])
        reg_matrix[-1, -1] = 1.0  # No penalizar fuerte la ventaja de localía
        beta = np.linalg.solve(X.T @ X + reg_matrix, X.T @ y_centered)

        ratings = {}
        for t, idx in team_idx.items():
            ratings[t] = {
                "ridge_ortg": float(mean_y + beta[idx]),
                "ridge_drtg": float(mean_y + beta[n_teams + idx]),
            }
        ratings["_league"] = {
            "mean_ortg": float(mean_y),
            "home_adv": float(beta[-1]),
        }
        return ratings

    def simulate_game(self, home_stats: dict, away_stats: dict, league_avg: dict) -> dict:
        exp_pace = (home_stats["pace"] * away_stats["pace"]) / league_avg["pace"]
        pace_std = np.sqrt((home_stats["pace_std"]**2 + away_stats["pace_std"]**2) / 2)

        hca = league_avg.get("home_adv", HOME_COURT_ADVANTAGE)
        half_hca = hca / 2.0

        exp_ortg_home = ((home_stats["ortg"] * away_stats["drtg"]) / league_avg["ortg"]) + half_hca
        exp_ortg_away = ((away_stats["ortg"] * home_stats["drtg"]) / league_avg["ortg"]) - half_hca

        std_eff_home = np.sqrt((home_stats["ortg_std"]**2 + away_stats["drtg_std"]**2) / 2)
        std_eff_away = np.sqrt((away_stats["ortg_std"]**2 + home_stats["drtg_std"]**2) / 2)

        # Usar t-Student (df=7) para capturar mejor rachas atípicas de triples y prórrogas
        sim_pace = exp_pace + self.rng.standard_t(df=7, size=self.n_sims) * (pace_std * 0.85)
        sim_ortg_home = exp_ortg_home + self.rng.standard_t(df=7, size=self.n_sims) * (std_eff_home * 0.85)
        sim_ortg_away = exp_ortg_away + self.rng.standard_t(df=7, size=self.n_sims) * (std_eff_away * 0.85)

        pts_home = np.maximum(70.0, sim_pace * (sim_ortg_home / 100.0))
        pts_away = np.maximum(70.0, sim_pace * (sim_ortg_away / 100.0))
        total_pts = pts_home + pts_away

        return {
            "pts_home": pts_home,
            "pts_away": pts_away,
            "total_pts": total_pts,
            "exp_pace": exp_pace,
            "home_win_prob": float(np.mean(pts_home > pts_away)),
            "away_win_prob": float(np.mean(pts_away > pts_home)),
            "mean_total": float(np.mean(total_pts)),
            "std_total": float(np.std(total_pts)),
        }

    def simulate_player_prop(
        self,
        player_stats: dict,
        game_pace: float,
        team_pace: float,
        opp_def_factor: float = 1.0,
    ) -> np.ndarray:
        """
        Modela minutos con Normal acotada y producción por minuto con Distribución Gamma
        (captura la asimetría real de puntos/rebotes/asistencias sin inflar los OVER).
        """
        sim_mins = np.clip(
            self.rng.normal(player_stats["min_mean"], player_stats["min_std"], self.n_sims),
            12.0,
            44.0,
        )
        pace_multiplier = game_pace / team_pace
        mu = max(0.05, player_stats["rate_per_min_mean"] * pace_multiplier * opp_def_factor)
        sigma = max(0.04, player_stats["rate_per_min_std"] * pace_multiplier)

        # Parametrización Gamma: shape k = (mu/sigma)^2, scale theta = (sigma^2)/mu
        shape_k = (mu / sigma) ** 2
        scale_theta = (sigma ** 2) / mu
        sim_rate = self.rng.gamma(shape=shape_k, scale=scale_theta, size=self.n_sims)

        return sim_mins * sim_rate

    @staticmethod
    def evaluate_market(
        sim_distribution: np.ndarray,
        line: float,
        odds_over: float,
        odds_under: float,
        market_weight: float = 0.45,
    ) -> list[dict]:
        """
        Aplica encogimiento bayesiano (45% peso al mercado) para exigir divergencias
        estadísticas sólidas antes de recomendar una apuesta.
        """
        raw_prob_over = float(np.mean(sim_distribution > line))
        raw_prob_under = float(np.mean(sim_distribution < line))

        opportunities = []
        for side, raw_prob, odds in [
            ("OVER", raw_prob_over, odds_over),
            ("UNDER", raw_prob_under, odds_under),
        ]:
            if odds <= 1.01:
                continue
            implied_prob = 1.0 / odds
            calibrated_prob = ((1.0 - market_weight) * raw_prob) + (market_weight * implied_prob)
            edge = calibrated_prob - implied_prob

            full_kelly = ((calibrated_prob * odds) - 1.0) / (odds - 1.0)
            stake_pct = max(0.0, min(MAX_STAKE_PCT, full_kelly * KELLY_FRACTION))

            opportunities.append({
                "side": side,
                "line": line,
                "odds": odds,
                "model_prob": round(calibrated_prob, 4),
                "implied_prob": round(implied_prob, 4),
                "edge": round(edge, 4),
                "stake_pct": round(stake_pct, 4),
            })
        return opportunities
