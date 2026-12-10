from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from config import DEV_CHANNEL_URL, MAX_FILE_CHECK_LIMIT, MAX_TEXT_CHECK_LIMIT


def start_message_ui(first_name: str) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        f"✦ <b>FLOW BIN STUDIO</b>\n"
        f"┌──────────────────────────\n"
        f"│ 👋 <b>Welcome, {first_name}</b>\n"
        f"│ ⚡ Generator • Extractor • Validator\n"
        f"└──────────────────────────\n\n"
        f"▸ <b>Generate:</b> <code>/bin 453590 20</code> <i>or</i> <code>/gen 453590 20</code>\n"
        f"▸ <b>BIN File Split Gen:</b> Send <code>.txt</code> BINs → enter qty (e.g. <code>1000</code>)\n"
        f"▸ <b>Smart Check / Extract:</b> Send <code>.txt</code> (up to {MAX_FILE_CHECK_LIMIT:,}) or <code>/chk</code> (up to {MAX_TEXT_CHECK_LIMIT})"
    )

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✦ Dev Channel", url=DEV_CHANNEL_URL),
                InlineKeyboardButton("◈ Guide", callback_data="help_info"),
            ]
        ]
    )
    return text, keyboard


def card_file_choice_ui(card_count: int, unique_bin_count: int, session_id: str) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        f"✦ <b>CARD FILE DETECTED</b>\n"
        f"┌──────────────────────────\n"
        f"│ 💳 <b>Total Lines:</b> <code>{card_count:,}</code>\n"
        f"│ 🏷️ <b>Unique BINs:</b> <code>{unique_bin_count:,}</code>\n"
        f"└──────────────────────────\n\n"
        f"<i>ဘာလုပ်ချင်ပါသလဲ? အောက်က Menu မှ ရွေးချယ်ပါ:</i>"
    )

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🔍 Check Cards", callback_data=f"cact_{session_id}_chk"),
                InlineKeyboardButton("📤 Export BIN (.txt)", callback_data=f"cact_{session_id}_bin"),
            ]
        ]
    )
    return text, keyboard


def gen_result_keyboard(bin_input: str, amount: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("↻ Re-generate", callback_data=f"regen_{bin_input}_{amount}"),
                InlineKeyboardButton("＋ 50 Cards", callback_data=f"regen_{bin_input}_{amount + 50}"),
            ]
        ]
    )


def help_message_ui() -> str:
    return (
        "◈ <b>FLOW BIN STUDIO • GUIDE</b>\n"
        "┌──────────────────────────\n"
        "│ 1️⃣ <b>Card File Menu:</b> Card ဖိုင်ပို့ရင် <b>Check Cards</b> နဲ့ <b>Export BIN (.txt)</b> ရွေးနိုင်သည်\n"
        "│ 2️⃣ <b>BIN File Split:</b> BIN ဖိုင်ပို့ပြီး <code>1000</code> ရိုက်ပို့ရင် BIN အားလုံး မျှခြေခွဲထုတ်ပေးသည်\n"
        "│ 3️⃣ <b>Smart Filter:</b> Duplicate ဖယ်ခြင်း၊ LIVE / EXPIRED / DEAD / BIN / Bank ခွဲထုတ်ခြင်း\n"
        "└──────────────────────────"
    )


def check_summary_ui(analysis: dict, session_id: str) -> tuple[str, InlineKeyboardMarkup]:
    by_status = analysis["by_status"]
    by_bin = analysis["by_bin"]
    bin_meta = analysis["bin_meta"]

    raw_total = analysis.get("raw_total", analysis["total"])
    total = analysis["total"]
    dupe_count = len(analysis.get("duplicates", []))
    live_count = len(by_status.get("LIVE", []))
    exp_count = len(by_status.get("EXPIRED", []))
    dead_count = len(by_status.get("DEAD", [])) + len(by_status.get("INVALID", []))

    bin_lines = []
    for b, items in list(by_bin.items())[:8]:
        meta = bin_meta.get(b, {})
        country = meta.get("country", "Unknown")
        code = meta.get("country_code", "XX")
        bank = meta.get("bank", "Unknown Bank")
        bin_lines.append(
            f"  <code>{b}</code> (<b>{len(items)}</b>) • <b>{country}</b> [{code}] • <i>{bank}</i>"
        )

    if len(by_bin) > 8:
        bin_lines.append(f"  <i>... +{len(by_bin) - 8} more BINs in report</i>")

    bin_section = "\n".join(bin_lines) if bin_lines else "  <i>None</i>"

    text = (
        f"✦ <b>BULK CHECK REPORT</b>\n"
        f"┌──────────────────────────\n"
        f"│ 📥 <b>Input:</b> <code>{raw_total:,}</code>\n"
        f"│ ♻️ <b>Dupes Removed:</b> <code>{dupe_count:,}</code>\n"
        f"│ 📊 <b>Unique:</b> <code>{total:,}</code>\n"
        f"│ 🟢 <b>LIVE:</b> <code>{live_count:,}</code>\n"
        f"│ 🟡 <b>EXPIRED:</b> <code>{exp_count:,}</code>\n"
        f"│ 🔴 <b>DEAD/INV:</b> <code>{dead_count:,}</code>\n"
        f"│ 🏷️ <b>BINs:</b> <code>{len(by_bin):,}</code>\n"
        f"└──────────────────────────\n\n"
        f"🏦 <b>BIN • COUNTRY • BANK</b>\n"
        f"{bin_section}\n\n"
        f"📥 <b>Export Format (.txt)</b>"
    )

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"🟢 LIVE ({live_count})", callback_data=f"exp_{session_id}_live"),
                InlineKeyboardButton(f"🟡 EXPIRED ({exp_count})", callback_data=f"exp_{session_id}_expired"),
            ],
            [
                InlineKeyboardButton(f"🔴 DEAD ({dead_count})", callback_data=f"exp_{session_id}_dead"),
                InlineKeyboardButton(f"♻️ DUPES ({dupe_count})", callback_data=f"exp_{session_id}_dupes"),
            ],
            [
                InlineKeyboardButton("🗂 By BIN", callback_data=f"exp_{session_id}_by_bin"),
                InlineKeyboardButton("🌍 BIN/Bank", callback_data=f"exp_{session_id}_bin_info"),
            ],
            [
                InlineKeyboardButton(f"📄 All Unique ({total})", callback_data=f"exp_{session_id}_all"),
            ],
        ]
    )
    return text, keyboard
