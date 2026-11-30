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

def format_daily_picks(picks: list[dict], bankroll: float) -> str:
    if not picks:
        return "🏀 *NBA Monte Carlo Bot*\nNo se detectaron apuestas con +EV que superen los filtros de seguridad hoy."

    lines = [
        "🏀 *SELECCIONES NBA DEL DÍA (+EV Monte Carlo)*",
        f"💰 *Bankroll actual:* `${bankroll:.2f}`\n",
    ]
    for idx, p in enumerate(picks, start=1):
        lines.append(
            f"*{idx}. {p['matchup']}*\n"
            f"• Mercado: `{p['market_type']}` → *{p['selection']}*\n"
            f"• Cuota: `{p['odds']:.2f}` | Prob. Modelo: `{p['model_prob']*100:.1f}%`\n"
            f"• Ventaja (Edge): `+{p['edge']*100:.1f}%` | Stake: `${p['stake_amount']:.2f}`\n"
        )
    return "\n".join(lines)

def format_settlement_report(summary: dict) -> str:
    return (
        "📊 *CIERRE Y RENDIMIENTO HISTÓRICO NBA*\n\n"
        f"• *Balance actual:* `${summary['balance']:.2f}`\n"
        f"• *Récord:* `{summary['wins']}W - {summary['losses']}L` ({summary['win_rate_pct']}% acierto)\n"
        f"• *Total invertido:* `${summary['invested']:.2f}`\n"
        f"• *Ganancia neta:* `${summary['net_profit']:+.2f}`\n"
        f"• *ROI:* `{summary['roi_pct']:+.2f}%`"
    )