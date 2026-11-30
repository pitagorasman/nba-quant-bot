import numpy as np
from src.config import N_SIMULATIONS, HOME_COURT_ADVANTAGE, KELLY_FRACTION, MAX_STAKE_PCT

class NBAMonteCarloEngine:
    def __init__(self, n_sims: int = N_SIMULATIONS, seed: int | None = None):
        self.n_sims = n_sims
        self.rng = np.random.default_rng(seed)

    def simulate_game(self, home_stats: dict, away_stats: dict, league_avg: dict) -> dict:
        """
        Simula un partido completo de NBA basado en Posesiones y Eficiencia (ORtg / DRtg).
        """
        # 1. Posesiones esperadas del enfrentamiento
        exp_pace = (home_stats["pace"] * away_stats["pace"]) / league_avg["pace"]
        pace_std = np.sqrt((home_stats["pace_std"]**2 + away_stats["pace_std"]**2) / 2)

        # 2. Eficiencia esperada ajustada por rival y localía
        half_hca = HOME_COURT_ADVANTAGE / 2.0
        exp_ortg_home = ((home_stats["ortg"] * away_stats["drtg"]) / league_avg["ortg"]) + half_hca
        exp_ortg_away = ((away_stats["ortg"] * home_stats["drtg"]) / league_avg["ortg"]) - half_hca

        # Desviación estándar combinada de eficiencia
        std_eff_home = np.sqrt((home_stats["ortg_std"]**2 + away_stats["drtg_std"]**2) / 2)
        std_eff_away = np.sqrt((away_stats["ortg_std"]**2 + home_stats["drtg_std"]**2) / 2)

        # 3. Muestreo de Monte Carlo (vectorizado en NumPy)
        sim_pace = self.rng.normal(exp_pace, pace_std, self.n_sims)
        sim_ortg_home = self.rng.normal(exp_ortg_home, std_eff_home, self.n_sims)
        sim_ortg_away = self.rng.normal(exp_ortg_away, std_eff_away, self.n_sims)

        pts_home = sim_pace * (sim_ortg_home / 100.0)
        pts_away = sim_pace * (sim_ortg_away / 100.0)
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
        Simula puntos, rebotes o asistencias de un jugador modelando:
        Producción = Minutos_simulados * Tasa_por_minuto_simulada * Factor_ritmo * Factor_rival
        """
        # Simular minutos en cancha (truncado entre 0 y 48)
        sim_mins = np.clip(
            self.rng.normal(player_stats["min_mean"], player_stats["min_std"], self.n_sims),
            0.0,
            48.0,
        )

        # Tasa por minuto ajustada por el ritmo esperado del partido vs ritmo habitual del equipo
        pace_multiplier = game_pace / team_pace
        adj_rate_mean = player_stats["rate_per_min_mean"] * pace_multiplier * opp_def_factor
        adj_rate_std = player_stats["rate_per_min_std"] * pace_multiplier

        sim_rate = np.maximum(0.0, self.rng.normal(adj_rate_mean, adj_rate_std, self.n_sims))
        return sim_mins * sim_rate

    @staticmethod
    def evaluate_market(sim_distribution: np.ndarray, line: float, odds_over: float, odds_under: float) -> list[dict]:
        """
        Calcula probabilidad propia, Edge (+EV) y Stake sugerido (Quarter-Kelly) para Over y Under.
        """
        prob_over = float(np.mean(sim_distribution > line))
        prob_under = float(np.mean(sim_distribution < line))

        opportunities = []
        for side, prob, odds in [("OVER", prob_over, odds_over), ("UNDER", prob_under, odds_under)]:
            if odds <= 1.01:
                continue
            implied_prob = 1.0 / odds
            edge = prob - implied_prob
            # Fórmula de Kelly fraccionado
            full_kelly = ((prob * odds) - 1.0) / (odds - 1.0)
            stake_pct = max(0.0, min(MAX_STAKE_PCT, full_kelly * KELLY_FRACTION))

            opportunities.append({
                "side": side,
                "line": line,
                "odds": odds,
                "model_prob": round(prob, 4),
                "implied_prob": round(implied_prob, 4),
                "edge": round(edge, 4),
                "stake_pct": round(stake_pct, 4),
            })
        return opportunities