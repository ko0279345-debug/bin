import asyncio
import logging
import re
import threading
import time
import uuid
from telegram import InputMediaDocument, Update
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from config import BOT_TOKEN, HOST, MAX_FILE_BYTES, MAX_GEN_LIMIT, MAX_TEXT_CHECK_LIMIT, PORT
from core import (
    analyze_cards_batch,
    build_export_file,
    build_extracted_bins_file,
    detect_file_type,
    extract_bins_from_cards,
    generate_cards_payload,
    generate_multi_bin_payload,
    parse_bins_from_lines,
)
from flask_app import flask_app
from ui import (
    card_file_choice_ui,
    check_summary_ui,
    gen_result_keyboard,
    help_message_ui,
    start_message_ui,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

CHECK_SESSIONS: dict[str, dict] = {}
PENDING_BIN_FILES: dict[int, dict] = {}
PENDING_CARD_FILES: dict[str, dict] = {}
STATE_LOCK = threading.Lock()

SPINNER_FRAMES = ["◐", "◓", "◑", "◒"]


def _prune_old_entries(store: dict, max_items: int = 100, ttl_sec: int = 900):
    now = time.time()
    expired_keys = [k for k, v in store.items() if now - v.get("ts", now) > ttl_sec]
    for k in expired_keys:
        del store[k]
    while len(store) >= max_items:
        oldest_key = next(iter(store))
        del store[oldest_key]


def save_session(analysis: dict) -> str:
    session_id = uuid.uuid4().hex[:10]
    with STATE_LOCK:
        _prune_old_entries(CHECK_SESSIONS, max_items=100, ttl_sec=1800)
        CHECK_SESSIONS[session_id] = {"data": analysis, "ts": time.time()}
    return session_id


def get_session(session_id: str) -> dict | None:
    with STATE_LOCK:
        entry = CHECK_SESSIONS.get(session_id)
        return entry["data"] if entry else None


def save_card_file_choice(lines: list[str], bins: list[str]) -> str:
    choice_id = uuid.uuid4().hex[:10]
    with STATE_LOCK:
        _prune_old_entries(PENDING_CARD_FILES, max_items=100, ttl_sec=900)
        PENDING_CARD_FILES[choice_id] = {"lines": lines, "bins": bins, "ts": time.time()}
    return choice_id


def pop_card_file_choice(choice_id: str) -> dict | None:
    with STATE_LOCK:
        entry = PENDING_CARD_FILES.pop(choice_id, None)
        if not entry or time.time() - entry.get("ts", 0) > 900:
            return None
        return entry


def set_pending_bins(user_id: int, bins: list[str]):
    with STATE_LOCK:
        PENDING_BIN_FILES[user_id] = {"bins": bins, "ts": time.time()}


def pop_pending_bins(user_id: int) -> list[str] | None:
    with STATE_LOCK:
        entry = PENDING_BIN_FILES.pop(user_id, None)
        if not entry or time.time() - entry.get("ts", 0) > 600:
            return None
        return entry["bins"]


def has_pending_bins(user_id: int) -> bool:
    with STATE_LOCK:
        entry = PENDING_BIN_FILES.get(user_id)
        if not entry:
            return False
        if time.time() - entry.get("ts", 0) > 600:
            PENDING_BIN_FILES.pop(user_id, None)
            return False
        return True


def build_progress_bar(pct: int) -> str:
    pct = max(0, min(100, pct))
    filled = pct // 10
    return f"<code>[{'▰' * filled}{'▱' * (10 - filled)}]</code> <b>{pct}%</b>"


async def animate_task(status_msg, base_title: str, worker_coro, interval: float = 1.1):
    task = asyncio.create_task(worker_coro)
    step = 0
    pct = 20
    while not task.done():
        frame = SPINNER_FRAMES[step % len(SPINNER_FRAMES)]
        bar = build_progress_bar(pct)
        try:
            await status_msg.edit_text(
                f"✦ <b>{frame} {base_title}</b>\n{bar}\n<i>Processing in background...</i>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        step += 1
        pct = min(90, pct + 15)
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=interval)
        except asyncio.TimeoutError:
            pass

    return await task


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    try:
        first_name = update.effective_user.first_name if update.effective_user else "User"
        text, reply_markup = start_message_ui(first_name)
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
    except Exception as e:
        logger.exception("Error in start_command: %s", e)


async def send_generated_cards(message_obj, bin_input: str, amount: int):
    clean_bin = re.sub(r"[^0-9xX]", "", bin_input)
    if len(clean_bin) < 6:
        await message_obj.reply_text("⚠️ BIN သည် အနည်းဆုံး ၆ လုံး ရှိရပါမည်။")
        return

    wait_msg = await message_obj.reply_text(
        f"✦ <b>◐ Initializing Generator</b>\n{build_progress_bar(20)}\n<i>Preparing cards...</i>",
        parse_mode=ParseMode.HTML,
    )

    caption, file_buffer = await animate_task(
        wait_msg,
        f"Generating BIN <code>{bin_input}</code>",
        asyncio.to_thread(generate_cards_payload, bin_input, amount),
        interval=1.0,
    )
    reply_markup = gen_result_keyboard(bin_input, amount)

    try:
        await wait_msg.delete()
    except Exception:
        pass

    await message_obj.reply_document(
        document=file_buffer,
        filename=file_buffer.name,
        caption=caption,
        parse_mode=ParseMode.HTML,
        reply_markup=reply_markup,
    )


async def read_txt_lines(context: ContextTypes.DEFAULT_TYPE, doc) -> list[str]:
    file_name = (doc.file_name or "").lower()
    if not file_name.endswith(".txt") and doc.mime_type != "text/plain":
        raise ValueError("ONLY_TXT")

    if doc.file_size and doc.file_size > MAX_FILE_BYTES:
        raise ValueError("FILE_TOO_LARGE")

    tg_file = await asyncio.wait_for(context.bot.get_file(doc.file_id), timeout=20.0)
    byte_data = await asyncio.wait_for(tg_file.download_as_bytearray(), timeout=30.0)
    text_content = await asyncio.to_thread(
        lambda b: bytes(b).decode("utf-8", errors="ignore"), byte_data
    )
    return text_content.splitlines()


async def start_bin_file_prompt(message_obj, context: ContextTypes.DEFAULT_TYPE, doc, user_id: int):
    wait_msg = await message_obj.reply_text(
        f"✦ <b>◐ Loading BIN File</b>\n{build_progress_bar(25)}\n<i>Parsing BIN patterns...</i>",
        parse_mode=ParseMode.HTML,
    )

    lines = await read_txt_lines(context, doc)
    bins = await asyncio.to_thread(parse_bins_from_lines, lines)

    if not bins:
        await wait_msg.edit_text(
            "❌ ဖိုင်ထဲတွင် valid BIN (အနည်းဆုံး ၆ လုံး) မတွေ့ပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    set_pending_bins(user_id, bins)
    sample_bins = ", ".join([f"<code>{b}</code>" for b in bins[:6]])
    more_txt = f" (+{len(bins) - 6} more)" if len(bins) > 6 else ""

    await wait_msg.edit_text(
        f"✦ <b>BIN LIST READY</b>\n"
        f"┌──────────────────────────\n"
        f"│ 🏷️ <b>Unique BINs:</b> <code>{len(bins):,}</code>\n"
        f"│ 📋 <b>Sample:</b> {sample_bins}{more_txt}\n"
        f"└──────────────────────────\n\n"
        f"🔢 <b>Amount ဘယ်လောက် ထုတ်ချင်ပါသလဲ?</b>\n"
        f"<i>ဥပမာ:</i> <code>1000</code> <i>(BIN အားလုံးကို မျှခြေခွဲပြီး 1,000 ပြည့်အောင် ထုတ်ပေးပါမည်)။</i>",
        parse_mode=ParseMode.HTML,
    )


async def bin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    try:
        user_id = update.effective_user.id if update.effective_user else 0
        if update.message.document:
            await start_bin_file_prompt(update.message, context, update.message.document, user_id)
            return

        if context.args:
            bin_input = context.args[0]
            amount = (
                int(context.args[1])
                if (len(context.args) > 1 and context.args[1].isdigit())
                else 10
            )
            await send_generated_cards(update.message, bin_input, amount)
            return

        await update.message.reply_text(
            "✦ <b>BIN GENERATOR</b>\n"
            "• <code>/bin 453590 20</code>\n"
            "• သို့မဟုတ် BIN များစွာပါတဲ့ <code>.txt</code> ဖိုင်ပို့ပြီး Amount ရိုက်ထည့်ပါ။",
            parse_mode=ParseMode.HTML,
        )
    except ValueError as ve:
        if str(ve) == "ONLY_TXT":
            await update.message.reply_text("⚠️ <code>.txt</code> ဖိုင်ကိုသာ ပို့ပေးပါ။", parse_mode=ParseMode.HTML)
        elif str(ve) == "FILE_TOO_LARGE":
            await update.message.reply_text("⚠️ File size 5MB ထက် မကျော်ရပါ။")
    except Exception as e:
        logger.exception("Error in bin_command: %s", e)
        await update.message.reply_text("⚠️ BIN လုပ်ဆောင်စဉ် အမှားအယွင်း ဖြစ်သွားပါသည်။")


async def gen_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    try:
        user_id = update.effective_user.id if update.effective_user else 0
        if update.message.document:
            await start_bin_file_prompt(update.message, context, update.message.document, user_id)
            return

        if not context.args:
            await update.message.reply_text(
                "✦ <b>CARD GENERATOR</b>\n"
                "• <code>/gen 453590 20</code>\n"
                "• သို့မဟုတ် BIN များစွာပါတဲ့ <code>.txt</code> ဖိုင်ပို့ပြီး Amount ရိုက်ထည့်ပါ။",
                parse_mode=ParseMode.HTML,
            )
            return

        bin_input = context.args[0]
        amount = (
            int(context.args[1])
            if (len(context.args) > 1 and context.args[1].isdigit())
            else 10
        )
        await send_generated_cards(update.message, bin_input, amount)
    except ValueError as ve:
        if str(ve) == "ONLY_TXT":
            await update.message.reply_text("⚠️ <code>.txt</code> ဖိုင်ကိုသာ ပို့ပေးပါ။", parse_mode=ParseMode.HTML)
        elif str(ve) == "FILE_TOO_LARGE":
            await update.message.reply_text("⚠️ File size 5MB ထက် မကျော်ရပါ။")
    except Exception as e:
        logger.exception("Error in gen_command: %s", e)
        await update.message.reply_text("⚠️ Generate လုပ်စဉ် အမှားအယွင်း ဖြစ်သွားပါသည်။")


async def process_and_reply_lines(message_obj, lines: list[str]):
    valid_lines = [line.strip() for line in lines if line.strip()]
    if not valid_lines:
        await message_obj.reply_text(
            "❌ <b>စစ်ဆေးလိုသော Card မတွေ့ပါ။</b>\n"
            "ဥပမာ: <code>/chk 4535901234567890|05|2028|123</code> သို့မဟုတ် <code>.txt</code> ဖိုင်ပို့ပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    status_msg = await message_obj.reply_text(
        f"✦ <b>◐ Starting Bulk Validation</b>\n{build_progress_bar(15)}\n<i>Deduplicating & scanning {len(valid_lines):,} lines...</i>",
        parse_mode=ParseMode.HTML,
    )

    try:
        analysis = await animate_task(
            status_msg,
            f"Validating {len(valid_lines):,} cards",
            asyncio.wait_for(asyncio.to_thread(analyze_cards_batch, valid_lines), timeout=60.0),
            interval=1.2,
        )
        session_id = await asyncio.to_thread(save_session, analysis)
        summary_text, reply_markup = check_summary_ui(analysis, session_id)

        await status_msg.edit_text(
            summary_text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
        )
    except asyncio.TimeoutError:
        await status_msg.edit_text(
            "⚠️ <b>Timeout:</b> BIN lookup ကြာနေပါသည်။ ဖိုင်အရေအတွက် လျှော့ပြီး ထပ်စမ်းကြည့်ပါ။",
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:
        logger.exception("Error in process_and_reply_lines: %s", e)
        await status_msg.edit_text(
            "⚠️ <b>Error:</b> Card များ စစ်ဆေးနေစဉ် ပြဿနာတစ်ခု ဖြစ်သွားပါသည်။",
            parse_mode=ParseMode.HTML,
        )


async def chk_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    try:
        if update.message.document:
            lines = await read_txt_lines(context, update.message.document)
            await process_and_reply_lines(update.message, lines)
            return

        raw_text = update.message.text.partition(" ")[2].strip() if update.message.text else ""
        lines = raw_text.splitlines()[:MAX_TEXT_CHECK_LIMIT]
        await process_and_reply_lines(update.message, lines)
    except ValueError as ve:
        if str(ve) == "ONLY_TXT":
            await update.message.reply_text("⚠️ <code>.txt</code> ဖိုင်ကိုသာ ပို့ပေးပါ။", parse_mode=ParseMode.HTML)
        elif str(ve) == "FILE_TOO_LARGE":
            await update.message.reply_text("⚠️ File size 5MB ထက် မကျော်ရပါ။")
    except Exception as e:
        logger.exception("Error in chk_command: %s", e)


async def document_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.document:
        return
    try:
        doc = update.message.document
        user_id = update.effective_user.id if update.effective_user else 0
        caption = (update.message.caption or "").strip().lower()

        if caption.startswith("/bin") or caption.startswith("/gen") or caption.startswith("/bins"):
            await start_bin_file_prompt(update.message, context, doc, user_id)
            return

        if caption.startswith("/chk"):
            lines = await read_txt_lines(context, doc)
            await process_and_reply_lines(update.message, lines)
            return

        wait_msg = await update.message.reply_text(
            f"✦ <b>◐ Scanning File Structure</b>\n{build_progress_bar(20)}\n<i>Detecting BINs or Cards...</i>",
            parse_mode=ParseMode.HTML,
        )

        lines = await read_txt_lines(context, doc)
        file_kind = await asyncio.to_thread(detect_file_type, lines)

        try:
            await wait_msg.delete()
        except Exception:
            pass

        if file_kind == "bins":
            bins = await asyncio.to_thread(parse_bins_from_lines, lines)
            if not bins:
                await update.message.reply_text("❌ Valid BIN မတွေ့ပါ။")
                return
            set_pending_bins(user_id, bins)
            sample_bins = ", ".join([f"<code>{b}</code>" for b in bins[:6]])
            more_txt = f" (+{len(bins) - 6} more)" if len(bins) > 6 else ""
            await update.message.reply_text(
                f"✦ <b>BIN FILE DETECTED</b>\n"
                f"┌──────────────────────────\n"
                f"│ 🏷️ <b>Unique BINs:</b> <code>{len(bins):,}</code>\n"
                f"│ 📋 <b>Sample:</b> {sample_bins}{more_txt}\n"
                f"└──────────────────────────\n\n"
                f"🔢 <b>Amount ဘယ်လောက် ထုတ်ချင်ပါသလဲ?</b>\n"
                f"<i>ဥပမာ:</i> <code>1000</code> <i>ဟု စာရိုက်ပို့ပါ။</i>",
                parse_mode=ParseMode.HTML,
            )
        elif file_kind == "cards":
            non_empty = [ln.strip() for ln in lines if ln.strip()]
            bins_found = await asyncio.to_thread(extract_bins_from_cards, non_empty)
            choice_id = save_card_file_choice(non_empty, bins_found)
            text, markup = card_file_choice_ui(len(non_empty), len(bins_found), choice_id)
            await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        else:
            await update.message.reply_text(
                "⚠️ ဖိုင်ထဲက data ကို BIN file ဟုလည်းကောင်း၊ Card file ဟုလည်းကောင်း ခွဲခြားမရပါ။\n"
                "Caption ဖြင့် <code>/bin</code> သို့မဟုတ် <code>/chk</code> ထည့်ပို့ပါ။",
                parse_mode=ParseMode.HTML,
            )
    except ValueError as ve:
        if str(ve) == "ONLY_TXT":
            await update.message.reply_text("⚠️ <code>.txt</code> ဖိုင်ကိုသာ ပို့ပေးပါ။", parse_mode=ParseMode.HTML)
        elif str(ve) == "FILE_TOO_LARGE":
            await update.message.reply_text("⚠️ File size 5MB ထက် မကျော်ရပါ။")
    except asyncio.TimeoutError:
        await update.message.reply_text("⚠️ ဖိုင် Download လုပ်ရာတွင် အချိန်ကြာသွားပါသည်။")
    except Exception as e:
        logger.exception("Error in document_handler: %s", e)
        await update.message.reply_text("⚠️ ဖိုင်ကို ဖတ်ရာတွင် အမှားအယွင်း ဖြစ်သွားပါသည်။")


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return
    try:
        text = update.message.text.strip()
        user_id = update.effective_user.id if update.effective_user else 0

        digits_only = re.sub(r"[,\s]", "", text)
        if has_pending_bins(user_id) and digits_only.isdigit():
            bins = pop_pending_bins(user_id)
            if bins:
                total_amount = min(max(1, int(digits_only)), MAX_GEN_LIMIT)
                wait_msg = await update.message.reply_text(
                    f"✦ <b>◐ Balancing {total_amount:,} Cards</b>\n{build_progress_bar(20)}\n<i>Distributing across {len(bins):,} BINs...</i>",
                    parse_mode=ParseMode.HTML,
                )
                caption, file_buf = await animate_task(
                    wait_msg,
                    f"Generating {total_amount:,} cards evenly",
                    asyncio.to_thread(generate_multi_bin_payload, bins, total_amount),
                    interval=1.1,
                )
                try:
                    await wait_msg.delete()
                except Exception:
                    pass
                await update.message.reply_document(
                    document=file_buf,
                    filename=file_buf.name,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                )
                return

        parts = re.split(r"[\s|]+", text)
        bin_input = parts[0]
        amount = int(parts[1]) if (len(parts) > 1 and parts[1].isdigit()) else 10
        clean_bin = re.sub(r"[^0-9xX]", "", bin_input)

        if len(clean_bin) >= 6 and (clean_bin.isdigit() or "x" in clean_bin.lower()):
            await send_generated_cards(update.message, bin_input, amount)
    except Exception as e:
        logger.exception("Error in text_handler: %s", e)


async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return
    try:
        await query.answer()
        data = query.data or ""
        user_id = query.from_user.id if query.from_user else 0

        if data.startswith("cact_"):
            # Format: cact_<choice_id>_<chk|bin>
            parts = data.split("_", 2)
            if len(parts) < 3:
                return
            choice_id, action = parts[1], parts[2]
            entry = pop_card_file_choice(choice_id)
            if not entry:
                await query.message.reply_text("⚠️ Request expired. ဖိုင်ကို ပြန်ပို့ပေးပါ။")
                return

            if action == "chk":
                try:
                    await query.message.delete()
                except Exception:
                    pass
                await process_and_reply_lines(query.message, entry["lines"])

            elif action == "bin":
                bins = entry["bins"]
                if not bins:
                    await query.message.reply_text("❌ BIN မထုတ်ယူနိုင်ခဲ့ပါ။")
                    return
                bin_file = await asyncio.to_thread(build_extracted_bins_file, bins)
                set_pending_bins(user_id, bins)
                await query.message.reply_document(
                    document=bin_file,
                    filename=bin_file.name,
                    caption=(
                        f"✦ <b>EXTRACTED BIN FILE</b>\n"
                        f"┌──────────────────────────\n"
                        f"│ 🏷️ <b>Unique BINs:</b> <code>{len(bins):,}</code>\n"
                        f"└──────────────────────────\n\n"
                        f"<i>ဒီ BIN တွေနဲ့ Card ထုတ်ချင်ရင် Amount (ဥပမာ <code>1000</code>) ရိုက်ပို့နိုင်ပါသည်။</i>"
                    ),
                    parse_mode=ParseMode.HTML,
                )

        elif data.startswith("regen_"):
            parts = data.split("_")
            bin_input = parts[1]
            amount = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 10

            caption, file_buffer = await asyncio.to_thread(generate_cards_payload, bin_input, amount)
            reply_markup = gen_result_keyboard(bin_input, amount)

            await query.edit_message_media(
                media=InputMediaDocument(
                    media=file_buffer,
                    filename=file_buffer.name,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                ),
                reply_markup=reply_markup,
            )

        elif data.startswith("exp_"):
            parts = data.split("_", 2)
            if len(parts) < 3:
                return
            session_id = parts[1]
            mode = parts[2]

            analysis = get_session(session_id)
            if not analysis:
                await query.message.reply_text("⚠️ Session ပြီးဆုံးသွားပါပြီ။ ဖိုင်ကို ပြန်ပို့ပြီး ထပ်စစ်ပါ။")
                return

            file_buf = await asyncio.to_thread(build_export_file, analysis, mode)
            await query.message.reply_document(
                document=file_buf,
                filename=file_buf.name,
                caption=f"📤 <b>Exported:</b> <code>{file_buf.name}</code>",
                parse_mode=ParseMode.HTML,
            )

        elif data == "help_info":
            await query.message.reply_text(help_message_ui(), parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.exception("Error in button_callback: %s", e)
        if query.message:
            await query.message.reply_text("⚠️ Request ကို လုပ်ဆောင်ရာတွင် အမှားအယွင်း ဖြစ်သွားပါသည်။")


async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Unhandled Telegram update error: %s", context.error)


def start_flask():
    flask_app.run(host=HOST, port=PORT, debug=False, use_reloader=False)


def main():
    flask_thread = threading.Thread(target=start_flask, daemon=True)
    flask_thread.start()
    print(f"🌐 Flask keep-alive listening on http://{HOST}:{PORT}/health")

    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .concurrent_updates(True)
        .build()
    )

    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("bin", bin_command))
    app.add_handler(CommandHandler("gen", gen_command))
    app.add_handler(CommandHandler("chk", chk_command))
    app.add_handler(MessageHandler(filters.Document.ALL, document_handler))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))
    app.add_error_handler(global_error_handler)

    print("🤖 Telegram Bot is running...")
    app.run_polling(stop_signals=None)


if __name__ == "__main__":
    main()
