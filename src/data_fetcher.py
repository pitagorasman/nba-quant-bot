import time
import requests
from datetime import datetime, timedelta
from nba_api.stats.static import players
from nba_api.stats.endpoints import (
    leaguedashteamstats,
    playergamelogs,
    scoreboardv2,
    boxscoretraditionalv2,
)
from src.config import ODDS_API_KEY, RECENT_GAMES_WINDOW

CUSTOM_HEADERS = {
    "Host": "stats.nba.com",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:120.0) Gecko/20100101 Firefox/120.0",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nba.com/",
    "Connection": "keep-alive",
}

def get_current_nba_season() -> str:
    now = datetime.utcnow()
    start_year = now.year if now.month >= 10 else now.year - 1
    return f"{start_year}-{str(start_year + 1)[-2:]}"

def get_team_advanced_stats() -> tuple[dict, dict]:
    season = get_current_nba_season()
    stats_req = leaguedashteamstats.LeagueDashTeamStats(
        season=season,
        measure_type_detailed_defense="Advanced",
        last_n_games=RECENT_GAMES_WINDOW,
        headers=CUSTOM_HEADERS,
        timeout=30,
    )
    df = stats_req.get_data_frames()[0]
    time.sleep(0.6)

    teams = {}
    for _, row in df.iterrows():
        teams[row["TEAM_NAME"]] = {
            "team_id": int(row["TEAM_ID"]),
            "pace": float(row["PACE"]),
            "pace_std": 3.2,
            "ortg": float(row["OFF_RATING"]),
            "ortg_std": 9.5,
            "drtg": float(row["DEF_RATING"]),
            "drtg_std": 9.5,
        }

    league_avg = {
        "pace": float(df["PACE"].mean()),
        "ortg": float(df["OFF_RATING"].mean()),
    }
    return teams, league_avg

def find_player_info(full_name: str) -> dict | None:
    matches = players.find_players_by_full_name(full_name)
    active = [p for p in matches if p.get("is_active")]
    return active[0] if active else (matches[0] if matches else None)

def get_player_recent_distribution(player_id: int, stat_col: str = "PTS") -> dict | None:
    season = get_current_nba_season()
    logs = playergamelogs.PlayerGameLogs(
        season_nullable=season,
        player_id_nullable=player_id,
        last_n_games_nullable=RECENT_GAMES_WINDOW,
        headers=CUSTOM_HEADERS,
        timeout=30,
    ).get_data_frames()[0]
    time.sleep(0.6)

    logs = logs[logs["MIN"] > 5]
    if len(logs) < 5:
        return None

    rate_per_min = logs[stat_col] / logs["MIN"]
    return {
        "team_name": logs.iloc[0]["TEAM_NAME"],
        "min_mean": float(logs["MIN"].mean()),
        "min_std": float(logs["MIN"].std(ddof=1)),
        "rate_per_min_mean": float(rate_per_min.mean()),
        "rate_per_min_std": float(rate_per_min.std(ddof=1)),
    }

def fetch_nba_game_odds() -> list[dict]:
    """Obtiene partidos del día y cuotas de Moneyline (h2h) y Totales (totals)."""
    if not ODDS_API_KEY:
        return []
    url = "https://api.the-odds-api.com/v4/sports/basketball_nba/odds"
    params = {
        "apiKey": ODDS_API_KEY,
        "regions": "us",
        "markets": "h2h,totals",
        "oddsFormat": "decimal",
    }
    resp = requests.get(url, params=params, timeout=20)
    resp.raise_for_status()
    return resp.json()

def fetch_event_player_props(event_id: str) -> dict:
    """Obtiene líneas de puntos, rebotes y asistencias de jugadores para un partido."""
    if not ODDS_API_KEY:
        return {}
    url = f"https://api.the-odds-api.com/v4/sports/basketball_nba/events/{event_id}/odds"
    params = {
        "apiKey": ODDS_API_KEY,
        "regions": "us",
        "markets": "player_points,player_rebounds,player_assists",
        "oddsFormat": "decimal",
    }
    resp = requests.get(url, params=params, timeout=20)
    if resp.status_code != 200:
        return {}
    return resp.json()

def fetch_completed_results(days_back: int = 2) -> dict:
    """
    Descarga marcadores finales y estadísticas de jugadores de los últimos días
    para liquidar apuestas pendientes.
    """
    results = {"games": {}, "players": {}}
    for d in range(1, days_back + 1):
        target_date = (datetime.utcnow() - timedelta(days=d)).strftime("%Y-%m-%d")
        sb = scoreboardv2.ScoreboardV2(
            game_date=target_date, headers=CUSTOM_HEADERS, timeout=30
        )
        dfs = sb.get_data_frames()
        time.sleep(0.6)

        game_header = dfs[0]
        line_score = dfs[1]

        for _, game in game_header.iterrows():
            if game["GAME_STATUS_ID"] != 3:  # 3 = Finalizado
                continue
            gid = game["GAME_ID"]
            scores = line_score[line_score["GAME_ID"] == gid]
            if len(scores) < 2:
                continue

            home_row = scores[scores["TEAM_ID"] == game["HOME_TEAM_ID"]].iloc[0]
            away_row = scores[scores["TEAM_ID"] == game["VISITOR_TEAM_ID"]].iloc[0]

            home_name = f"{home_row['TEAM_CITY_NAME']} {home_row['TEAM_NAME']}"
            away_name = f"{away_row['TEAM_CITY_NAME']} {away_row['TEAM_NAME']}"
            home_pts = float(home_row["PTS"])
            away_pts = float(away_row["PTS"])

            match_key = f"{away_name} @ {home_name}"
            results["games"][match_key] = {
                "home_team": home_name,
                "away_team": away_name,
                "home_pts": home_pts,
                "away_pts": away_pts,
                "total_pts": home_pts + away_pts,
            }

            # Obtener BoxScore para liquidar Player Props
            box = boxscoretraditionalv2.BoxScoreTraditionalV2(
                game_id=gid, headers=CUSTOM_HEADERS, timeout=30
            ).get_data_frames()[0]
            time.sleep(0.6)

            for _, p_row in box.iterrows():
                p_name = p_row["PLAYER_NAME"]
                results["players"][p_name] = {
                    "PTS": float(p_row["PTS"] or 0),
                    "REB": float(p_row["REB"] or 0),
                    "AST": float(p_row["AST"] or 0),
                }
    return results