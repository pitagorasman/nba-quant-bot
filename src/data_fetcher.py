import time
import requests
import numpy as np
from datetime import datetime, timedelta
from src.config import ODDS_API_KEY, RECENT_GAMES_WINDOW

ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
ESPN_WEB = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba"
HEADERS = {"User-Agent": "Mozilla/5.0"}

# Normalización de nombres entre ESPN y The Odds API (ej. LA Clippers vs Los Angeles Clippers)
TEAM_NAME_ALIASES = {
    "LA Clippers": "Los Angeles Clippers",
}

def _normalize_team(name: str) -> str:
    return TEAM_NAME_ALIASES.get(name, name)

def get_team_advanced_stats() -> tuple[dict, dict]:
    """
    Calcula Pace, ORtg y DRtg reales a partir de los últimos N partidos finalizados
    usando los boxscores públicos de ESPN (sin bloqueos en GitHub Actions).
    """
    teams_meta = requests.get(f"{ESPN_BASE}/teams", headers=HEADERS, timeout=20).json()
    team_list = teams_meta["sports"][0]["leagues"][0]["teams"]

    raw_stats = {}
    for item in team_list:
        t = item["team"]
        tid = t["id"]
        tname = _normalize_team(t["displayName"])
        raw_stats[tid] = {
            "name": tname,
            "paces": [],
            "ortgs": [],
            "drtgs": [],
        }

    # Recorrer los últimos 25 días de partidos para reunir ~12-15 juegos recientes por equipo
    today = datetime.utcnow()
    for d in range(1, 26):
        date_str = (today - timedelta(days=d)).strftime("%Y%m%d")
        sb = requests.get(
            f"{ESPN_BASE}/scoreboard?dates={date_str}", headers=HEADERS, timeout=15
        ).json()
        for ev in sb.get("events", []):
            comp = ev["competitions"][0]
            if not comp["status"]["type"]["completed"]:
                continue
            gid = ev["id"]
            summary = requests.get(
                f"{ESPN_BASE}/summary?event={gid}", headers=HEADERS, timeout=15
            ).json()
            box_teams = summary.get("boxscore", {}).get("teams", [])
            if len(box_teams) < 2:
                continue

            parsed = []
            for bt in box_teams:
                tid = bt["team"]["id"]
                stats_dict = {s["name"]: s["displayValue"] for s in bt.get("statistics", [])}
                # FGA, FTA, OREB, TOV para estimar posesiones: FGA + 0.44*FTA - OREB + TOV
                fga = float(stats_dict.get("fieldGoalsMade-fieldGoalsAttempted", "0-0").split("-")[1])
                fta = float(stats_dict.get("freeThrowsMade-freeThrowsAttempted", "0-0").split("-")[1])
                oreb = float(stats_dict.get("offensiveRebounds", 0))
                tov = float(stats_dict.get("totalTurnovers", stats_dict.get("turnovers", 0)))
                pts = next(
                    (float(c["score"]) for c in comp["competitors"] if c["id"] == tid), 0.0
                )
                poss = max(75.0, fga + 0.44 * fta - oreb + tov)
                parsed.append({"tid": tid, "pts": pts, "poss": poss})

            avg_poss = (parsed[0]["poss"] + parsed[1]["poss"]) / 2.0
            for i in (0, 1):
                opp = 1 - i
                tid = parsed[i]["tid"]
                if tid in raw_stats and len(raw_stats[tid]["paces"]) < RECENT_GAMES_WINDOW:
                    raw_stats[tid]["paces"].append(avg_poss)
                    raw_stats[tid]["ortgs"].append((parsed[i]["pts"] / avg_poss) * 100.0)
                    raw_stats[tid]["drtgs"].append((parsed[opp]["pts"] / avg_poss) * 100.0)

    teams = {}
    all_paces, all_ortgs = [], []
    for tid, data in raw_stats.items():
        if not data["paces"]:
            continue
        pace_mean = float(np.mean(data["paces"]))
        ortg_mean = float(np.mean(data["ortgs"]))
        drtg_mean = float(np.mean(data["drtgs"]))
        teams[data["name"]] = {
            "team_id": int(tid),
            "pace": pace_mean,
            "pace_std": float(max(2.5, np.std(data["paces"], ddof=1))) if len(data["paces"]) > 1 else 3.2,
            "ortg": ortg_mean,
            "ortg_std": float(max(7.0, np.std(data["ortgs"], ddof=1))) if len(data["ortgs"]) > 1 else 9.5,
            "drtg": drtg_mean,
            "drtg_std": float(max(7.0, np.std(data["drtgs"], ddof=1))) if len(data["drtgs"]) > 1 else 9.5,
        }
        all_paces.append(pace_mean)
        all_ortgs.append(ortg_mean)

    league_avg = {
        "pace": float(np.mean(all_paces)),
        "ortg": float(np.mean(all_ortgs)),
    }
    return teams, league_avg

def find_player_info(full_name: str) -> dict | None:
    url = f"https://site.web.api.espn.com/apis/common/v3/search?query={requests.utils.quote(full_name)}&limit=5&type=player"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    if resp.status_code != 200:
        return None
    for item in resp.json().get("items", []):
        if item.get("league") == "nba":
            return {"id": item["id"], "full_name": item["displayName"]}
    return None

def get_player_recent_distribution(player_id: str, stat_col: str = "PTS") -> dict | None:
    """Extrae game logs recientes del jugador desde ESPN y calcula tasa por minuto."""
    url = f"{ESPN_WEB}/athletes/{player_id}/gamelog"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    if resp.status_code != 200:
        return None

    data = resp.json()
    labels = data.get("labels", [])
    if "MIN" not in labels or stat_col not in labels:
        return None

    min_idx = labels.index("MIN")
    stat_idx = labels.index(stat_col)

    mins_list, rates_list = [], []
    team_name = ""
    for season_type in data.get("seasonTypes", []):
        for cat in season_type.get("categories", []):
            for ev in cat.get("events", []):
                stats = ev.get("stats", [])
                if len(stats) <= max(min_idx, stat_idx):
                    continue
                try:
                    mins = float(stats[min_idx])
                    val = float(stats[stat_idx])
                except ValueError:
                    continue
                if mins >= 18.0:
                    mins_list.append(mins)
                    rates_list.append(val / mins)
                if len(mins_list) >= RECENT_GAMES_WINDOW:
                    break

    if len(mins_list) < 5:
        return None

    # Obtener equipo actual del perfil del jugador
    athlete_resp = requests.get(f"{ESPN_WEB}/athletes/{player_id}", headers=HEADERS, timeout=15)
    if athlete_resp.status_code == 200:
        t_info = athlete_resp.json().get("athlete", {}).get("team", {})
        team_name = _normalize_team(t_info.get("displayName", ""))

    return {
        "team_name": team_name,
        "min_mean": float(np.mean(mins_list)),
        "min_std": float(max(2.0, np.std(mins_list, ddof=1))),
        "rate_per_min_mean": float(np.mean(rates_list)),
        "rate_per_min_std": float(max(0.05, np.std(rates_list, ddof=1))),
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
    """Descarga marcadores finales y boxscores de jugadores desde ESPN para liquidar apuestas."""
    results = {"games": {}, "players": {}}
    for d in range(1, days_back + 1):
        date_str = (datetime.utcnow() - timedelta(days=d)).strftime("%Y%m%d")
        sb = requests.get(
            f"{ESPN_BASE}/scoreboard?dates={date_str}", headers=HEADERS, timeout=15
        ).json()
        for ev in sb.get("events", []):
            comp = ev["competitions"][0]
            if not comp["status"]["type"]["completed"]:
                continue

            home_c = next(c for c in comp["competitors"] if c["homeAway"] == "home")
            away_c = next(c for c in comp["competitors"] if c["homeAway"] == "away")
            home_name = _normalize_team(home_c["team"]["displayName"])
            away_name = _normalize_team(away_c["team"]["displayName"])
            home_pts = float(home_c["score"])
            away_pts = float(away_c["score"])

            match_key = f"{away_name} @ {home_name}"
            results["games"][match_key] = {
                "home_team": home_name,
                "away_team": away_name,
                "home_pts": home_pts,
                "away_pts": away_pts,
                "total_pts": home_pts + away_pts,
            }

            summary = requests.get(
                f"{ESPN_BASE}/summary?event={ev['id']}", headers=HEADERS, timeout=15
            ).json()
            for team_box in summary.get("boxscore", {}).get("players", []):
                for stat_group in team_box.get("statistics", []):
                    names = stat_group.get("names", [])
                    if not {"PTS", "REB", "AST"}.issubset(set(names)):
                        continue
                    i_pts = names.index("PTS")
                    i_reb = names.index("REB")
                    i_ast = names.index("AST")
                    for ath in stat_group.get("athletes", []):
                        p_name = ath["athlete"]["displayName"]
                        st = ath.get("stats", [])
                        if len(st) > max(i_pts, i_reb, i_ast):
                            results["players"][p_name] = {
                                "PTS": float(st[i_pts] or 0),
                                "REB": float(st[i_reb] or 0),
                                "AST": float(st[i_ast] or 0),
                            }
    return results
