import argparse
import os
from datetime import datetime
from src.config import (
    MIN_EDGE,
    MIN_PROB_TOTALS,
    MIN_PROB_MONEYLINE,
    KELLY_FRACTION,
    MAX_STAKE_PCT,
)
from src.data_fetcher import (
    get_team_advanced_stats,
    find_player_info,
    get_player_recent_distribution,
    fetch_nba_game_odds,
    fetch_event_player_props,
    fetch_completed_results,
)
from src.monte_carlo import NBAMonteCarloEngine
from src.database import BetTrackerDB
from src.telegram_bot import (
    send_telegram_message,
    format_daily_picks,
    format_settlement_report,
)

PROP_MAP = {
    "player_points": ("PTS", "PLAYER_PTS"),
    "player_rebounds": ("REB", "PLAYER_REB"),
    "player_assists": ("AST", "PLAYER_AST"),
}

def extract_best_two_way_odds(bookmakers: list[dict], market_key: str) -> dict:
    """Extrae las mejores cuotas Over/Under o Home/Away disponibles entre casas."""
    best = {}
    for bm in bookmakers:
        for m in bm.get("markets", []):
            if m["key"] != market_key:
                continue
            for out in m.get("outcomes", []):
                name = out["name"]
                point = out.get("point")
                price = float(out["price"])
                key = (name, point)
                if key not in best or price > best[key]:
                    best[key] = price
    return best

def extract_player_prop_lines(bookmakers: list[dict], market_key: str) -> dict:
    """Agrupa líneas Over/Under por jugador para un mercado de Player Props."""
    props = {}
    for bm in bookmakers:
        for m in bm.get("markets", []):
            if m["key"] != market_key:
                continue
            for out in m.get("outcomes", []):
                player_name = out.get("description")
                side = out.get("name")  # 'Over' o 'Under'
                point = out.get("point")
                price = float(out["price"])
                if not player_name or point is None:
                    continue
                props.setdefault((player_name, point), {})
                if side not in props[(player_name, point)] or price > props[(player_name, point)][side]:
                    props[(player_name, point)][side] = price
    return props

def run_predictions():
    db = BetTrackerDB()
    engine = NBAMonteCarloEngine()
    bankroll = db.get_current_bankroll()

    print("1. Descargando métricas avanzadas de equipos NBA...")
    teams_stats, league_avg = get_team_advanced_stats()

    print("2. Consultando cartelera y cuotas del día...")
    events = fetch_nba_game_odds()
    if not events:
        send_telegram_message("🏀 *NBA Monte Carlo Bot*\nNo hay partidos NBA con cuotas disponibles hoy.")
        return

    candidate_picks = []

    for ev in events:
        home_team = ev["home_team"]
        away_team = ev["away_team"]
        matchup = f"{away_team} @ {home_team}"
        game_date = ev["commence_time"][:10]
        event_id = ev["id"]

        if home_team not in teams_stats or away_team not in teams_stats:
            continue

        # 3. Simulación Monte Carlo del Partido
        sim_res = engine.simulate_game(
            teams_stats[home_team], teams_stats[away_team], league_avg
        )

        # Evaluar Mercado Principal: TOTALES (Puntos)
        totals_odds = extract_best_two_way_odds(ev.get("bookmakers", []), "totals")
        lines = set(pt for (_, pt) in totals_odds.keys() if pt is not None)
        for line in lines:
            odds_over = totals_odds.get(("Over", line), 0.0)
            odds_under = totals_odds.get(("Under", line), 0.0)
            opps = engine.evaluate_market(sim_res["total_pts"], line, odds_over, odds_under)
            for op in opps:
                if op["model_prob"] >= MIN_PROB_TOTALS and op["edge"] >= MIN_EDGE and op["stake_pct"] > 0:
                    candidate_picks.append({
                        "game_date": game_date,
                        "game_id": event_id,
                        "matchup": matchup,
                        "market_type": "TOTAL",
                        "selection": f"{op['side']} {op['line']}",
                        "odds": op["odds"],
                        "model_prob": op["model_prob"],
                        "edge": op["edge"],
                        "stake_amount": round(bankroll * op["stake_pct"], 2),
                    })

        # Evaluar Mercado Secundario: GANADOR (Moneyline solo si es muy seguro)
        h2h_odds = extract_best_two_way_odds(ev.get("bookmakers", []), "h2h")
        for team_name, prob in [
            (home_team, sim_res["home_win_prob"]),
            (away_team, sim_res["away_win_prob"]),
        ]:
            odds = h2h_odds.get((team_name, None), 0.0)
            if odds <= 1.01 or prob < MIN_PROB_MONEYLINE:
                continue
            implied = 1.0 / odds
            edge = prob - implied
            if edge >= MIN_EDGE:
                full_kelly = ((prob * odds) - 1.0) / (odds - 1.0)
                stake_pct = max(0.0, min(MAX_STAKE_PCT, full_kelly * KELLY_FRACTION))
                if stake_pct > 0:
                    candidate_picks.append({
                        "game_date": game_date,
                        "game_id": event_id,
                        "matchup": matchup,
                        "market_type": "MONEYLINE",
                        "selection": f"{team_name} ML",
                        "odds": odds,
                        "model_prob": round(prob, 4),
                        "edge": round(edge, 4),
                        "stake_amount": round(bankroll * stake_pct, 2),
                    })

        # Evaluar Mercado de Jugadores: PLAYER PROPS (Puntos, Rebotes, Asistencias)
        props_data = fetch_event_player_props(event_id)
        prop_books = props_data.get("bookmakers", [])
        for api_market, (stat_col, db_market_label) in PROP_MAP.items():
            player_lines = extract_player_prop_lines(prop_books, api_market)
            for (player_name, line), sides in player_lines.items():
                odds_over = sides.get("Over", 0.0)
                odds_under = sides.get("Under", 0.0)
                if odds_over <= 1.01 and odds_under <= 1.01:
                    continue

                p_info = find_player_info(player_name)
                if not p_info:
                    continue
                p_dist = get_player_recent_distribution(p_info["id"], stat_col=stat_col)
                if not p_dist:
                    continue

                p_team = p_dist["team_name"]
                team_pace = teams_stats[p_team]["pace"] if p_team in teams_stats else league_avg["pace"]
                sim_player = engine.simulate_player_prop(
                    p_dist, game_pace=sim_res["exp_pace"], team_pace=team_pace
                )
                opps = engine.evaluate_market(sim_player, line, odds_over, odds_under)
                for op in opps:
                    if op["model_prob"] >= MIN_PROB_TOTALS and op["edge"] >= MIN_EDGE and op["stake_pct"] > 0:
                        candidate_picks.append({
                            "game_date": game_date,
                            "game_id": event_id,
                            "matchup": matchup,
                            "market_type": db_market_label,
                            "selection": f"{player_name} {op['side']} {op['line']} {stat_col}",
                            "odds": op["odds"],
                            "model_prob": op["model_prob"],
                            "edge": op["edge"],
                            "stake_amount": round(bankroll * op["stake_pct"], 2),
                        })

    # Ordenar por mayor Edge (+EV) y seleccionar los 6 mejores picks del día
    candidate_picks.sort(key=lambda x: x["edge"], reverse=True)
    top_picks = candidate_picks[:6]

    for pick in top_picks:
        db.save_pick(pick)

    msg = format_daily_picks(top_picks, bankroll)
    send_telegram_message(msg)
    print(f"Proceso completado. {len(top_picks)} picks enviados.")

def run_settlement():
    db = BetTrackerDB()
    pending = db.get_pending_bets()
    if not pending:
        print("No hay apuestas pendientes por liquidar.")
        return

    print(f"Liquidando {len(pending)} apuestas pendientes...")
    results = fetch_completed_results(days_back=2)

    for bet in pending:
        m_type = bet["market_type"]
        selection = bet["selection"]
        matchup = bet["matchup"]

        # 1. Liquidar Totales de Partido
        if m_type == "TOTAL" and matchup in results["games"]:
            actual_total = results["games"][matchup]["total_pts"]
            parts = selection.split()  # Ej: ['OVER', '224.5']
            side, line = parts[0], float(parts[1])
            if actual_total == line:
                status = "PUSH"
            elif (side == "OVER" and actual_total > line) or (side == "UNDER" and actual_total < line):
                status = "WON"
            else:
                status = "LOST"
            db.settle_bet(bet["id"], status, actual_total)

        # 2. Liquidar Ganador (Moneyline)
        elif m_type == "MONEYLINE" and matchup in results["games"]:
            g = results["games"][matchup]
            picked_team = selection.replace(" ML", "").strip()
            winner = g["home_team"] if g["home_pts"] > g["away_pts"] else g["away_team"]
            actual_margin = g["home_pts"] - g["away_pts"]
            status = "WON" if picked_team == winner else "LOST"
            db.settle_bet(bet["id"], status, actual_margin)

        # 3. Liquidar Logros de Jugadores (Player Props)
        elif m_type.startswith("PLAYER_"):
            # Formato esperado: "Luka Doncic OVER 31.5 PTS"
            tokens = selection.rsplit(" ", 3)
            if len(tokens) == 4:
                p_name, side, line_str, stat_col = tokens
                line = float(line_str)
                if p_name in results["players"]:
                    actual_val = results["players"][p_name][stat_col]
                    if actual_val == line:
                        status = "PUSH"
                    elif (side == "OVER" and actual_val > line) or (side == "UNDER" and actual_val < line):
                        status = "WON"
                    else:
                        status = "LOST"
                    db.settle_bet(bet["id"], status, actual_val)

    summary = db.get_performance_summary()
    report = format_settlement_report(summary)
    send_telegram_message(report)
    print("Liquidación finalizada y reporte enviado.")

if __name__ == "__main__":
    os.makedirs("data", exist_ok=True)
    parser = argparse.ArgumentParser(description="NBA Monte Carlo Betting Engine")
    parser.add_argument("--mode", choices=["predict", "settle"], required=True)
    args = parser.parse_args()

    if args.mode == "predict":
        run_predictions()
    elif args.mode == "settle":
        run_settlement()