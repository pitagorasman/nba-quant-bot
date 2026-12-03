import argparse
import json
import os
import sqlite3
from datetime import datetime
from src.config import (
    MIN_EDGE,
    MIN_PROB_TOTALS,
    MIN_PROB_MONEYLINE,
    KELLY_FRACTION,
    MAX_STAKE_PCT,
    DB_PATH,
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
    send_split_daily_picks,
    format_settlement_report,
)

PROP_MAP = {
    "player_points": ("PTS", "PLAYER_PTS"),
    "player_rebounds": ("REB", "PLAYER_REB"),
    "player_assists": ("AST", "PLAYER_AST"),
}


def extract_best_two_way_odds(bookmakers: list[dict], market_key: str) -> dict:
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
    props = {}
    for bm in bookmakers:
        for m in bm.get("markets", []):
            if m["key"] != market_key:
                continue
            for out in m.get("outcomes", []):
                player_name = out.get("description")
                side = out.get("name")
                point = out.get("point")
                price = float(out["price"])
                if not player_name or point is None:
                    continue
                props.setdefault((player_name, point), {})
                if side not in props[(player_name, point)] or price > props[(player_name, point)][side]:
                    props[(player_name, point)][side] = price
    return props


def export_webapp_json(latest_picks: list[dict] | None = None):
    os.makedirs("docs", exist_ok=True)
    json_path = "docs/data.json"

    existing = {"updated_at": "", "daily_picks": [], "history": []}
    if os.path.exists(json_path):
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            pass

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM bets ORDER BY id DESC LIMIT 100").fetchall()
    conn.close()

    payload = {
        "updated_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
        "daily_picks": latest_picks if latest_picks is not None else existing.get("daily_picks", []),
        "history": [dict(r) for r in rows],
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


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
        export_webapp_json([])
        return

    total_picks = []
    moneyline_picks = []
    player_picks = []

    # Caché en memoria para no repetir consultas HTTP a ESPN por el mismo jugador
    player_info_cache = {}
    player_dist_cache = {}

    for ev in events:
        home_team = ev["home_team"]
        away_team = ev["away_team"]
        matchup = f"{away_team} @ {home_team}"
        game_date = ev["commence_time"][:10]
        event_id = ev["id"]

        if home_team not in teams_stats or away_team not in teams_stats:
            continue

        sim_res = engine.simulate_game(
            teams_stats[home_team], teams_stats[away_team], league_avg
        )

        # 1. Mercado Principal: TOTALES DE PUNTOS DEL JUEGO
        totals_odds = extract_best_two_way_odds(ev.get("bookmakers", []), "totals")
        lines = set(pt for (_, pt) in totals_odds.keys() if pt is not None)
        for line in lines:
            odds_over = totals_odds.get(("Over", line), 0.0)
            odds_under = totals_odds.get(("Under", line), 0.0)
            opps = engine.evaluate_market(
                sim_res["total_pts"], line, odds_over, odds_under, market_weight=0.35
            )
            for op in opps:
                if op["model_prob"] >= MIN_PROB_TOTALS and op["edge"] >= MIN_EDGE:
                    total_picks.append({
                        "game_date": game_date,
                        "game_id": event_id,
                        "matchup": matchup,
                        "market_type": "TOTAL",
                        "selection": f"{op['side']} {op['line']} PTS (Proy: {sim_res['mean_total']:.1f})",
                        "raw_selection": f"{op['side']} {op['line']}",
                        "odds": op["odds"],
                        "model_prob": op["model_prob"],
                        "edge": op["edge"],
                        "stake_pct": op["stake_pct"],
                        "stake_amount": round(bankroll * max(0.01, op["stake_pct"]), 2),
                    })

        # 2. Mercado Secundario: GANADOR (Moneyline seguro)
        h2h_odds = extract_best_two_way_odds(ev.get("bookmakers", []), "h2h")
        for team_name, prob in [
            (home_team, sim_res["home_win_prob"]),
            (away_team, sim_res["away_win_prob"]),
        ]:
            odds = h2h_odds.get((team_name, None), 0.0)
            if odds <= 1.01 or prob < MIN_PROB_MONEYLINE:
                continue
            implied = 1.0 / odds
            calibrated = 0.65 * prob + 0.35 * implied
            edge = calibrated - implied
            if edge >= 0.04:
                full_kelly = ((calibrated * odds) - 1.0) / (odds - 1.0)
                stake_pct = max(0.01, min(MAX_STAKE_PCT, full_kelly * KELLY_FRACTION))
                moneyline_picks.append({
                    "game_date": game_date,
                    "game_id": event_id,
                    "matchup": matchup,
                    "market_type": "MONEYLINE",
                    "selection": f"{team_name} ML",
                    "raw_selection": f"{team_name} ML",
                    "odds": odds,
                    "model_prob": round(calibrated, 4),
                    "edge": round(edge, 4),
                    "stake_pct": round(stake_pct, 4),
                    "stake_amount": round(bankroll * stake_pct, 2),
                })

        # 3. Mercado de Jugadores: PLAYER PROPS (Distribución Gamma + Ajuste Defensivo)
        props_data = fetch_event_player_props(event_id)
        prop_books = props_data.get("bookmakers", [])
        for api_market, (stat_col, db_market_label) in PROP_MAP.items():
            player_lines = extract_player_prop_lines(prop_books, api_market)
            for (player_name, line), sides in player_lines.items():
                odds_over = sides.get("Over", 0.0)
                odds_under = sides.get("Under", 0.0)
                if odds_over <= 1.01 and odds_under <= 1.01:
                    continue

                if player_name not in player_info_cache:
                    player_info_cache[player_name] = find_player_info(player_name)
                p_info = player_info_cache[player_name]
                if not p_info:
                    continue

                dist_key = (p_info["id"], stat_col)
                if dist_key not in player_dist_cache:
                    player_dist_cache[dist_key] = get_player_recent_distribution(
                        p_info["id"], stat_col=stat_col
                    )
                p_dist = player_dist_cache[dist_key]
                if not p_dist:
                    continue

                p_team = p_dist["team_name"]
                if p_team == home_team:
                    team_pace = teams_stats[home_team]["pace"]
                    opp_def_factor = teams_stats[away_team]["drtg"] / league_avg["ortg"]
                elif p_team == away_team:
                    team_pace = teams_stats[away_team]["pace"]
                    opp_def_factor = teams_stats[home_team]["drtg"] / league_avg["ortg"]
                else:
                    team_pace = league_avg["pace"]
                    opp_def_factor = 1.0

                sim_player = engine.simulate_player_prop(
                    p_dist,
                    game_pace=sim_res["exp_pace"],
                    team_pace=team_pace,
                    opp_def_factor=opp_def_factor,
                )
                opps = engine.evaluate_market(
                    sim_player, line, odds_over, odds_under, market_weight=0.45
                )
                for op in opps:
                    if op["model_prob"] >= MIN_PROB_TOTALS and op["edge"] >= MIN_EDGE:
                        player_picks.append({
                            "game_date": game_date,
                            "game_id": event_id,
                            "matchup": matchup,
                            "market_type": db_market_label,
                            "selection": f"{player_name} {op['side']} {op['line']} {stat_col}",
                            "raw_selection": f"{player_name} {op['side']} {op['line']} {stat_col}",
                            "odds": op["odds"],
                            "model_prob": op["model_prob"],
                            "edge": op["edge"],
                            "stake_pct": op["stake_pct"],
                            "stake_amount": round(bankroll * max(0.01, op["stake_pct"]), 2),
                        })

    total_picks.sort(key=lambda x: x["edge"], reverse=True)
    moneyline_picks.sort(key=lambda x: x["model_prob"], reverse=True)
    player_picks.sort(key=lambda x: x["edge"], reverse=True)

    game_picks = total_picks[:3] + moneyline_picks[:2]
    prop_picks = player_picks[:3]
    selected_picks = game_picks + prop_picks

    for pick in selected_picks:
        db_record = dict(pick)
        db_record["selection"] = pick["raw_selection"]
        db.save_pick(db_record)

    export_webapp_json(selected_picks)
    send_split_daily_picks(game_picks, prop_picks, bankroll)
    print(f"Proceso completado. {len(selected_picks)} picks enviados.")


def run_settlement():
    db = BetTrackerDB()
    pending = db.get_pending_bets()
    if not pending:
        print("No hay apuestas pendientes por liquidar.")
        export_webapp_json()
        return

    print(f"Liquidando {len(pending)} apuestas pendientes...")
    results = fetch_completed_results(days_back=2)
    settled_items = []

    for bet in pending:
        m_type = bet["market_type"]
        selection = bet["selection"]
        matchup = bet["matchup"]

        if m_type == "TOTAL" and matchup in results["games"]:
            actual_total = results["games"][matchup]["total_pts"]
            parts = selection.split()
            side, line = parts[0], float(parts[1])
            if actual_total == line:
                status = "PUSH"
            elif (side == "OVER" and actual_total > line) or (side == "UNDER" and actual_total < line):
                status = "WON"
            else:
                status = "LOST"
            db.settle_bet(bet["id"], status, actual_total)
            settled_items.append({
                "matchup": matchup,
                "selection": selection,
                "odds": bet["odds"],
                "status": status,
                "actual_value": f"{actual_total:.0f} pts",
            })

        elif m_type == "MONEYLINE" and matchup in results["games"]:
            g = results["games"][matchup]
            picked_team = selection.replace(" ML", "").strip()
            winner = g["home_team"] if g["home_pts"] > g["away_pts"] else g["away_team"]
            actual_margin = g["home_pts"] - g["away_pts"]
            status = "WON" if picked_team == winner else "LOST"
            db.settle_bet(bet["id"], status, actual_margin)
            settled_items.append({
                "matchup": matchup,
                "selection": selection,
                "odds": bet["odds"],
                "status": status,
                "actual_value": f"{g['away_pts']:.0f}-{g['home_pts']:.0f} ({winner})",
            })

        elif m_type.startswith("PLAYER_"):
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
                    settled_items.append({
                        "matchup": matchup,
                        "selection": selection,
                        "odds": bet["odds"],
                        "status": status,
                        "actual_value": f"{actual_val:.0f} {stat_col}",
                    })

    summary = db.get_performance_summary()
    export_webapp_json()
    report = format_settlement_report(summary, settled_items)
    send_telegram_message(report)
    print(f"Liquidación finalizada ({len(settled_items)} apuestas resueltas) y reporte enviado.")


if __name__ == "__main__":
    os.makedirs("data", exist_ok=True)
    parser = argparse.ArgumentParser(description="NBA Monte Carlo Betting Engine")
    parser.add_argument("--mode", choices=["predict", "settle"], required=True)
    args = parser.parse_args()

    if args.mode == "predict":
        run_predictions()
    elif args.mode == "settle":
        run_settlement()
