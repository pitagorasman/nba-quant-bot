import time
import requests
import numpy as np
from datetime import datetime, timedelta
from src.config import ODDS_API_KEY, RECENT_GAMES_WINDOW

ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
ESPN_WEB = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba"
HEADERS = {"User-Agent": "Mozilla/5.0"}

# Normalización de nombres de equipos en ESPN
TEAM_NAME_ALIASES = {
    "LA Clippers": "Los Angeles Clippers",
}


def _normalize_team(name: str) -> str:
    return TEAM_NAME_ALIASES.get(name, name)


def _american_to_decimal(ml: float | int | str | None) -> float:
    if ml is None:
        return 0.0
    try:
        val = float(ml)
        if val >= 100:
            return round(1.0 + (val / 100.0), 2)
        if val <= -100:
            return round(1.0 + (100.0 / abs(val)), 2)
    except (ValueError, TypeError):
        pass
    return 0.0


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

    today = datetime.utcnow()
    for d in range(1, 26):
        date_str = (today - timedelta(days=d)).strftime("%Y%m%d")
        try:
            sb = requests.get(
                f"{ESPN_BASE}/scoreboard?dates={date_str}", headers=HEADERS, timeout=15
            ).json()
        except Exception:
            continue

        for ev in sb.get("events", []):
            comp = ev["competitions"][0]
            if not comp["status"]["type"]["completed"]:
                continue
            gid = ev["id"]
            try:
                summary = requests.get(
                    f"{ESPN_BASE}/summary?event={gid}", headers=HEADERS, timeout=15
                ).json()
            except Exception:
                continue

            box_teams = summary.get("boxscore", {}).get("teams", [])
            if len(box_teams) < 2:
                continue

            parsed = []
            for bt in box_teams:
                tid = bt["team"]["id"]
                stats_dict = {s["name"]: s["displayValue"] for s in bt.get("statistics", [])}
                try:
                    fga = float(stats_dict.get("fieldGoalsMade-fieldGoalsAttempted", "0-0").split("-")[1])
                    fta = float(stats_dict.get("freeThrowsMade-freeThrowsAttempted", "0-0").split("-")[1])
                except (ValueError, IndexError):
                    fga, fta = 85.0, 20.0
                oreb = float(stats_dict.get("offensiveRebounds", 0) or 0)
                tov = float(stats_dict.get("totalTurnovers", stats_dict.get("turnovers", 0)) or 0)
                pts = next(
                    (float(c["score"]) for c in comp["competitors"] if c["id"] == tid), 0.0
                )
                poss = max(75.0, fga + 0.44 * fta - oreb + tov)
                parsed.append({"tid": tid, "pts": pts, "poss": poss})

            if len(parsed) < 2:
                continue

            avg_poss = (parsed[0]["poss"] + parsed[1]["poss"]) / 2.0
            for i in (0, 1):
                opp = 1 - i
                tid = parsed[i]["tid"]
                if tid in raw_stats and len(raw_stats[tid]["paces"]) < RECENT_GAMES_WINDOW:
                    raw_stats[tid]["paces"].append(avg_poss)
                    raw_stats[tid]["ortgs"].append((parsed[i]["pts"] / avg_poss) * 100.0)
                    raw_stats[tid]["drtgs"].append((parsed[opp]["pts"] / avg_poss) * 100.0)
        time.sleep(0.1)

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
        "pace": float(np.mean(all_paces)) if all_paces else 99.0,
        "ortg": float(np.mean(all_ortgs)) if all_ortgs else 114.0,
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

    athlete_resp = requests.get(f"{ESPN_WEB}/athletes/{player_id}", headers=HEADERS, timeout=15)
    if athlete_resp.status_code == 200:
        t_info = athlete_resp.json().get("athlete", {}).get("team", {})
        team_name = _normalize_team(t_info.get("displayName", ""))

    return {
        "team_name": team_name,
        "min_mean": float(np.median(mins_list)),
        "min_std": float(max(2.0, np.std(mins_list, ddof=1))),
        "rate_per_min_mean": float(np.mean(rates_list)),
        "rate_per_min_std": float(max(0.05, np.std(rates_list, ddof=1))),
    }


def fetch_nba_game_odds() -> list[dict]:
    """
    Obtiene partidos NBA del día y cuotas de Moneyline (h2h) y Totales (totals)
    directamente desde el scoreboard público de ESPN (0 créditos, sin API key).
    """
    today_str = datetime.utcnow().strftime("%Y%m%d")
    url = f"{ESPN_BASE}/scoreboard?dates={today_str}"
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    events_raw = resp.json().get("events", [])

    formatted_events = []
    for ev in events_raw:
        comp = ev.get("competitions", [{}])[0]
        state = (
            ev.get("status", {}).get("type", {}).get("state")
            or comp.get("status", {}).get("type", {}).get("state", "")
        )
        if state != "pre":
            continue

        competitors = comp.get("competitors", [])
        if len(competitors) != 2:
            continue

        home_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
        away_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
        if not home_c or not away_c:
            continue

        home_name = _normalize_team(home_c["team"]["displayName"])
        away_name = _normalize_team(away_c["team"]["displayName"])

        odds_list = comp.get("odds", [])
        h2h_outcomes = []
        total_outcomes = []

        if odds_list and isinstance(odds_list[0], dict):
            primary = odds_list[0]
            h_ml = _american_to_decimal(primary.get("homeTeamOdds", {}).get("moneyLine"))
            a_ml = _american_to_decimal(primary.get("awayTeamOdds", {}).get("moneyLine"))
            if h_ml > 1.01:
                h2h_outcomes.append({"name": home_name, "price": h_ml})
            if a_ml > 1.01:
                h2h_outcomes.append({"name": away_name, "price": a_ml})

            if primary.get("overUnder") is not None:
                line = float(primary["overUnder"])
                o_odds = _american_to_decimal(primary.get("overOdds")) or 1.91
                u_odds = _american_to_decimal(primary.get("underOdds")) or 1.91
                total_outcomes.append({"name": "Over", "point": line, "price": o_odds})
                total_outcomes.append({"name": "Under", "point": line, "price": u_odds})

        markets = []
        if h2h_outcomes:
            markets.append({"key": "h2h", "outcomes": h2h_outcomes})
        if total_outcomes:
            markets.append({"key": "totals", "outcomes": total_outcomes})

        formatted_events.append({
            "id": ev["id"],
            "commence_time": ev.get("date", ""),
            "home_team": home_name,
            "away_team": away_name,
            "bookmakers": [{"key": "espn", "markets": markets}] if markets else [],
        })

    return formatted_events


def fetch_event_player_props(event_id: str) -> dict:
    """
    Obtiene líneas de jugadores si hay créditos activos en The Odds API.
    Si responde 401 (sin créditos), omite en silencio sin detener el bot.
    """
    if not ODDS_API_KEY:
        return {}
    url = f"https://api.the-odds-api.com/v4/sports/basketball_nba/events/{event_id}/odds"
    params = {
        "apiKey": ODDS_API_KEY,
        "regions": "us",
        "markets": "player_points,player_rebounds,player_assists",
        "oddsFormat": "decimal",
    }
    try:
        resp = requests.get(url, params=params, timeout=15)
        if resp.status_code != 200:
            return {}
        return resp.json()
    except Exception:
        return {}


def fetch_completed_results(days_back: int = 2) -> dict:
    """Descarga marcadores finales y boxscores de jugadores desde ESPN para liquidar apuestas."""
    results = {"games": {}, "players": {}}
    for d in range(1, days_back + 1):
        date_str = (datetime.utcnow() - timedelta(days=d)).strftime("%Y%m%d")
        try:
            sb = requests.get(
                f"{ESPN_BASE}/scoreboard?dates={date_str}", headers=HEADERS, timeout=15
            ).json()
        except Exception:
            continue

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

            try:
                summary = requests.get(
                    f"{ESPN_BASE}/summary?event={ev['id']}", headers=HEADERS, timeout=15
                ).json()
            except Exception:
                continue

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
