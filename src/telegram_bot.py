import time
import requests
from src.config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID


def send_telegram_message(text: str):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[Telegram desactivado - imprime en consola]\n", text)
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "Markdown",
    }
    resp = requests.post(url, json=payload, timeout=15)
    resp.raise_for_status()


def send_split_daily_picks(game_picks: list[dict], player_picks: list[dict], bankroll: float):
    # Mensaje 1: Totales de Puntos del Partido y Ganador
    if game_picks:
        lines_g = [
            "🏀 *1/2 PRONÓSTICOS NBA: PUNTOS DE JUEGO Y GANADOR*",
            f"💰 *Bankroll:* `${bankroll:.2f}`\n",
        ]
        for idx, p in enumerate(game_picks, start=1):
            lines_g.append(
                f"*{idx}. {p['matchup']}*\n"
                f"• Mercado: `{p['market_type']}` → *{p['selection']}*\n"
                f"• Cuota: `{p['odds']:.2f}` | Prob: `{p['model_prob']*100:.1f}%` | Edge: `+{p['edge']*100:.1f}%`\n"
                f"• Stake sugerido: `${p['stake_amount']:.2f}`\n"
            )
        send_telegram_message("\n".join(lines_g))
        time.sleep(1.0)
    else:
        send_telegram_message("🏀 *1/2 PRONÓSTICOS NBA (JUEGOS)*\nNo hubo líneas de totales/ganador con ventaja >= 6.5% hoy.")

    # Mensaje 2: Logros de Jugadores (Player Props)
    if player_picks:
        lines_p = [
            "👤 *2/2 PRONÓSTICOS NBA: LOGROS DE JUGADORES*",
            f"💰 *Bankroll:* `${bankroll:.2f}`\n",
        ]
        for idx, p in enumerate(player_picks, start=1):
            lines_p.append(
                f"*{idx}. {p['matchup']}*\n"
                f"• Jugador: *{p['selection']}*\n"
                f"• Cuota: `{p['odds']:.2f}` | Prob: `{p['model_prob']*100:.1f}%` | Edge: `+{p['edge']*100:.1f}%`\n"
                f"• Stake sugerido: `${p['stake_amount']:.2f}`\n"
            )
        send_telegram_message("\n".join(lines_p))
    else:
        send_telegram_message("👤 *2/2 PRONÓSTICOS NBA (JUGADORES)*\nNo hubo props de jugadores con ventaja >= 6.5% hoy.")

def format_settlement_report(summary: dict, settled_items: list[dict] | None = None) -> str:
    lines = ["📊 *CIERRE Y RENDIMIENTO HISTÓRICO NBA*\n"]

    if settled_items:
        lines.append("📋 *Detalle de pronósticos liquidados:*")
        for item in settled_items:
            if item["status"] == "WON":
                icon = "✅"
            elif item["status"] == "LOST":
                icon = "❌"
            else:
                icon = "➖"

            lines.append(
                f"{icon} *{item['selection']}* ({item['matchup']})\n"
                f"   • Resultado real: `{item['actual_value']}` | Cuota: `{item['odds']:.2f}` | `{item['status']}`"
            )
        lines.append("")

    lines.extend([
        "💰 *Balance Acumulado:*",
        f"• *Balance actual:* `${summary['balance']:.2f}`",
        f"• *Récord:* `{summary['wins']}W - {summary['losses']}L` ({summary['win_rate_pct']}% acierto)",
        f"• *Total invertido:* `${summary['invested']:.2f}`",
        f"• *Ganancia neta:* `${summary['net_profit']:+.2f}`",
        f"• *ROI:* `{summary['roi_pct']:+.2f}%`",
    ])
    return "\n".join(lines)
