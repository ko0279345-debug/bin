import datetime
import io
import json
import random
import re
import urllib.request
from collections import defaultdict
from config import (
    BIN_LOOKUP_TIMEOUT,
    ENABLE_ONLINE_BIN_LOOKUP,
    MAX_FILE_CHECK_LIMIT,
    MAX_GEN_LIMIT,
    PREVIEW_LIMIT,
)

KNOWN_BINS: dict[str, tuple[str, str, str]] = {
    "453590": ("United States", "US", "Capital One"),
    "424242": ("United States", "US", "Stripe Test Bank"),
    "411111": ("United States", "US", "Chase Bank"),
    "552262": ("United States", "US", "Mastercard Test"),
    "378282": ("United States", "US", "American Express"),
    "454360": ("Thailand", "TH", "Kasikornbank (KBank)"),
    "513741": ("Thailand", "TH", "Siam Commercial Bank (SCB)"),
    "455790": ("Thailand", "TH", "Bangkok Bank"),
    "541333": ("Thailand", "TH", "Krungthai Bank"),
    "400000": ("United Kingdom", "GB", "Barclays Bank"),
    "471630": ("Japan", "JP", "Sumitomo Mitsui Card"),
    "530000": ("Singapore", "SG", "DBS Bank"),
}

_ONLINE_BIN_CACHE: dict[str, tuple[str, str, str]] = {}


def lookup_bin_info(bin_code: str) -> tuple[str, str, str]:
    clean = re.sub(r"\D", "", bin_code or "")
    prefix6 = clean[:6]
    prefix8 = clean[:8]

    if prefix8 in KNOWN_BINS:
        return KNOWN_BINS[prefix8]
    if prefix6 in KNOWN_BINS:
        return KNOWN_BINS[prefix6]
    if prefix6 in _ONLINE_BIN_CACHE:
        return _ONLINE_BIN_CACHE[prefix6]

    country_name = "Unknown Country"
    country_code = "XX"
    bank_name = "Unknown Bank"

    if ENABLE_ONLINE_BIN_LOOKUP and len(prefix6) >= 6:
        url = f"https://lookup.binlist.net/{prefix6}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "FlowBinBot/1.0", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=BIN_LOOKUP_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                country_obj = data.get("country") or {}
                bank_obj = data.get("bank") or {}
                country_name = country_obj.get("name") or country_name
                country_code = country_obj.get("alpha2") or country_code
                bank_name = bank_obj.get("name") or bank_name
        except Exception:
            pass

    result = (country_name, country_code, bank_name)
    _ONLINE_BIN_CACHE[prefix6] = result
    return result


def is_valid_luhn(card_number: str) -> bool:
    digits = [int(d) for d in card_number if d.isdigit()]
    if len(digits) < 13:
        return False
    checksum = 0
    for i, digit in enumerate(reversed(digits)):
        if i % 2 == 1:
            doubled = digit * 2
            checksum += doubled - 9 if doubled > 9 else doubled
        else:
            checksum += digit
    return checksum % 10 == 0


def generate_single_card(bin_pattern: str) -> str:
    clean_bin = re.sub(r"[^0-9xX]", "", bin_pattern)

    card_base = ""
    for char in clean_bin[:15]:
        if char.lower() == "x":
            card_base += str(random.randint(0, 9))
        else:
            card_base += char

    while len(card_base) < 15:
        card_base += str(random.randint(0, 9))

    digits = [int(d) for d in card_base]
    checksum = 0
    for i, digit in enumerate(reversed(digits)):
        if i % 2 == 0:
            doubled = digit * 2
            checksum += doubled - 9 if doubled > 9 else doubled
        else:
            checksum += digit

    check_digit = (10 - (checksum % 10)) % 10
    full_card = card_base + str(check_digit)

    month = f"{random.randint(1, 12):02d}"
    year = str(datetime.datetime.now().year + random.randint(1, 5))
    cvv = f"{random.randint(100, 999):03d}"

    return f"{full_card}|{month}|{year}|{cvv}"


def detect_file_type(lines: list[str]) -> str:
    sample = [ln.strip() for ln in lines if ln.strip()][:50]
    if not sample:
        return "unknown"

    card_like = 0
    bin_like = 0

    for ln in sample:
        parts = re.split(r"[|:/,\s]+", ln)
        first_digits = re.sub(r"\D", "", parts[0]) if parts else ""
        clean_pat = re.sub(r"[^0-9xX]", "", parts[0]) if parts else ""

        if len(first_digits) >= 13 or (len(parts) >= 2 and len(first_digits) >= 12):
            card_like += 1
        elif 6 <= len(clean_pat) <= 12 and (clean_pat.isdigit() or "x" in clean_pat.lower()):
            bin_like += 1

    if card_like >= bin_like and card_like > 0:
        return "cards"
    if bin_like > 0:
        return "bins"
    return "unknown"


def parse_bins_from_lines(lines: list[str]) -> list[str]:
    bins: list[str] = []
    seen: set[str] = set()
    for line in lines:
        for token in re.split(r"[\s,;:|]+", line.strip()):
            cleaned = re.sub(r"[^0-9xX]", "", token)
            if len(cleaned) >= 6 and (cleaned.isdigit() or "x" in cleaned.lower()):
                if cleaned not in seen:
                    seen.add(cleaned)
                    bins.append(cleaned)
    return bins


def extract_bins_from_cards(lines: list[str]) -> list[str]:
    """Extracts unique 6-digit BINs from card lines in order."""
    extracted: list[str] = []
    seen: set[str] = set()
    for line in lines:
        parts = re.split(r"[|:/,\s]+", line.strip())
        digits = re.sub(r"\D", "", parts[0]) if parts else ""
        if len(digits) >= 6:
            b6 = digits[:6]
            if b6 not in seen:
                seen.add(b6)
                extracted.append(b6)
    return extracted


def build_extracted_bins_file(bins: list[str]) -> io.BytesIO:
    content = "\n".join(bins) if bins else "No BINs found."
    buf = io.BytesIO(content.encode("utf-8"))
    buf.name = f"extracted_bins_{len(bins)}.txt"
    return buf


def distribute_even_counts(total_amount: int, num_bins: int) -> list[int]:
    if num_bins <= 0:
        return []
    total_amount = min(max(1, total_amount), MAX_GEN_LIMIT)
    base, remainder = divmod(total_amount, num_bins)
    return [base + (1 if i < remainder else 0) for i in range(num_bins)]


def generate_multi_bin_payload(bin_patterns: list[str], total_amount: int) -> tuple[str, io.BytesIO]:
    total_amount = min(max(1, total_amount), MAX_GEN_LIMIT)
    counts = distribute_even_counts(total_amount, len(bin_patterns))

    all_cards: list[str] = []
    per_bin_summary: list[str] = []

    for pat, cnt in zip(bin_patterns, counts):
        if cnt <= 0:
            continue
        batch = [generate_single_card(pat) for _ in range(cnt)]
        all_cards.extend(batch)
        per_bin_summary.append(f"  <code>{pat}</code> ➔ <b>{cnt:,}</b>")

    preview_cards = all_cards[:PREVIEW_LIMIT]
    formatted_preview = "\n".join([f"  <code>{c}</code>" for c in preview_cards])
    bin_breakdown_txt = "\n".join(per_bin_summary[:8])
    if len(per_bin_summary) > 8:
        bin_breakdown_txt += f"\n  <i>... +{len(per_bin_summary) - 8} more BINs</i>"

    extra_note = ""
    if len(all_cards) > PREVIEW_LIMIT:
        extra_note = f"\n  📦 <i>+{len(all_cards) - PREVIEW_LIMIT:,} more cards in attached file</i>"

    caption = (
        f"✦ <b>MULTI-BIN GENERATOR</b>\n"
        f"┌──────────────────────────\n"
        f"│ 🏷️ <b>BINs:</b> <code>{len(bin_patterns):,}</code>\n"
        f"│ 🔢 <b>Total:</b> <code>{len(all_cards):,}</code> cards\n"
        f"│ ⚖️ <b>Split:</b> Equal Distribution\n"
        f"└──────────────────────────\n\n"
        f"📊 <b>Allocation</b>\n{bin_breakdown_txt}\n\n"
        f"💳 <b>Sample Preview</b>\n{formatted_preview}"
        f"{extra_note}"
    )

    buf = io.BytesIO("\n".join(all_cards).encode("utf-8"))
    buf.name = f"MULTI_BIN_{len(bin_patterns)}bins_x{len(all_cards)}.txt"
    return caption, buf


def generate_cards_payload(bin_input: str, amount: int = 10) -> tuple[str, io.BytesIO]:
    amount = min(max(1, amount), MAX_GEN_LIMIT)
    cards = [generate_single_card(bin_input) for _ in range(amount)]

    preview_cards = cards[:PREVIEW_LIMIT]
    formatted_cards = "\n".join([f"  <code>{card}</code>" for card in preview_cards])

    extra_note = ""
    if amount > PREVIEW_LIMIT:
        remaining = amount - PREVIEW_LIMIT
        extra_note = f"\n  📦 <i>+{remaining:,} more cards in attached file</i>"

    now_str = datetime.datetime.now().strftime("%H:%M:%S")
    caption = (
        f"✦ <b>BIN GENERATOR</b>\n"
        f"┌──────────────────────────\n"
        f"│ 💳 <b>BIN:</b> <code>{bin_input}</code>\n"
        f"│ 🔢 <b>Qty:</b> <code>{amount:,}</code>\n"
        f"│ 🛡️ <b>Algo:</b> Luhn Mod-10\n"
        f"│ 🕒 <b>Time:</b> <code>{now_str}</code>\n"
        f"└──────────────────────────\n\n"
        f"💳 <b>Generated Cards</b>\n{formatted_cards}"
        f"{extra_note}\n\n"
        f"<i>Tap any card line to copy</i>"
    )

    safe_bin = re.sub(r"[^0-9xX]", "", bin_input)
    file_buffer = io.BytesIO("\n".join(cards).encode("utf-8"))
    file_buffer.name = f"BIN_{safe_bin}_x{amount}.txt"

    return caption, file_buffer


def check_single_card(
    card_input: str, bin_info_map: dict[str, tuple[str, str, str]] | None = None
) -> dict:
    raw_line = card_input.strip()
    parts = re.split(r"[|:/,\s]+", raw_line)
    card_num = re.sub(r"\D", "", parts[0]) if parts else ""

    if len(card_num) < 13:
        return {
            "raw": raw_line,
            "card": raw_line,
            "status": "INVALID",
            "msg": "Invalid Card Number",
            "bin": card_num[:6] if card_num else "UNKNOWN",
            "country": "Unknown Country",
            "country_code": "XX",
            "bank": "Unknown Bank",
        }

    month = parts[1] if len(parts) > 1 else "01"
    year = parts[2] if len(parts) > 2 else str(datetime.datetime.now().year + 2)
    cvv = parts[3] if len(parts) > 3 else "000"

    if len(year) == 2:
        year = f"20{year}"

    bin_code = card_num[:6]
    if bin_info_map and bin_code in bin_info_map:
        country, country_code, bank = bin_info_map[bin_code]
    else:
        country, country_code, bank = lookup_bin_info(bin_code)

    luhn_ok = is_valid_luhn(card_num)

    now = datetime.datetime.now()
    try:
        exp_month = int(month)
        exp_year = int(year)
        if not (1 <= exp_month <= 12):
            status = "INVALID"
            msg = "Invalid Expiry Month"
        elif (exp_year < now.year) or (exp_year == now.year and exp_month < now.month):
            status = "EXPIRED"
            msg = f"Expired ({month.zfill(2)}/{year})"
        elif not luhn_ok:
            status = "DEAD"
            msg = "Luhn Checksum Failed"
        else:
            status = "LIVE"
            msg = "Luhn Pass & Active Expiry"
    except ValueError:
        status = "INVALID"
        msg = "Invalid Expiry Date"

    formatted_card = f"{card_num}|{month.zfill(2)}|{year}|{cvv}"
    return {
        "raw": raw_line,
        "card": formatted_card,
        "status": status,
        "msg": msg,
        "bin": bin_code,
        "country": country,
        "country_code": country_code,
        "bank": bank,
    }


def analyze_cards_batch(lines: list[str]) -> dict:
    capped_lines = [line.strip() for line in lines if line.strip()][:MAX_FILE_CHECK_LIMIT]

    seen_keys: set[str] = set()
    unique_lines: list[str] = []
    duplicate_records: list[dict] = []

    for raw in capped_lines:
        parts = re.split(r"[|:/,\s]+", raw)
        c_num = re.sub(r"\D", "", parts[0]) if parts else ""
        mm = parts[1].zfill(2) if len(parts) > 1 and parts[1].isdigit() else "01"
        yy = (
            f"20{parts[2]}"
            if len(parts) > 2 and len(parts[2]) == 2
            else (parts[2] if len(parts) > 2 else "")
        )
        cvv = parts[3] if len(parts) > 3 else ""
        dedup_key = f"{c_num}|{mm}|{yy}|{cvv}" if len(c_num) >= 13 else raw

        if dedup_key in seen_keys:
            duplicate_records.append(
                {
                    "card": f"{c_num}|{mm}|{yy}|{cvv}" if len(c_num) >= 13 else raw,
                    "bin": c_num[:6] if len(c_num) >= 6 else "UNKNOWN",
                }
            )
        else:
            seen_keys.add(dedup_key)
            unique_lines.append(raw)

    unique_bins: set[str] = set()
    for line in unique_lines:
        parts = re.split(r"[|:/,\s]+", line)
        card_num = re.sub(r"\D", "", parts[0]) if parts else ""
        if len(card_num) >= 6:
            unique_bins.add(card_num[:6])

    bin_info_map: dict[str, tuple[str, str, str]] = {
        b: lookup_bin_info(b) for b in unique_bins
    }

    records = [check_single_card(line, bin_info_map) for line in unique_lines]

    by_status = defaultdict(list)
    by_bin = defaultdict(list)
    bin_meta = {}

    for item in records:
        by_status[item["status"]].append(item)
        b = item["bin"]
        by_bin[b].append(item)
        if b not in bin_meta:
            bin_meta[b] = {
                "country": item["country"],
                "country_code": item["country_code"],
                "bank": item["bank"],
            }

    return {
        "raw_total": len(capped_lines),
        "total": len(records),
        "duplicates": duplicate_records,
        "records": records,
        "by_status": dict(by_status),
        "by_bin": dict(by_bin),
        "bin_meta": bin_meta,
    }


def build_export_file(analysis: dict, mode: str) -> io.BytesIO:
    records = analysis["records"]
    by_status = analysis["by_status"]
    by_bin = analysis["by_bin"]
    bin_meta = analysis["bin_meta"]
    duplicates = analysis.get("duplicates", [])
    lines_out: list[str] = []
    filename = f"checked_{mode}.txt"

    if mode == "all":
        lines_out = [r["card"] for r in records]
        filename = "unique_checked_cards.txt"
    elif mode == "live":
        lines_out = [r["card"] for r in by_status.get("LIVE", [])]
        filename = "live_cards.txt"
    elif mode == "expired":
        lines_out = [r["card"] for r in by_status.get("EXPIRED", [])]
        filename = "expired_cards.txt"
    elif mode == "dead":
        dead_or_inv = by_status.get("DEAD", []) + by_status.get("INVALID", [])
        lines_out = [r["card"] for r in dead_or_inv]
        filename = "dead_cards.txt"
    elif mode == "dupes":
        lines_out = [d["card"] for d in duplicates]
        filename = "duplicate_cards.txt"
    elif mode == "by_bin":
        filename = "grouped_by_bin.txt"
        for b, items in by_bin.items():
            meta = bin_meta.get(b, {})
            lines_out.append(
                f"=== BIN: {b} | {meta.get('country', 'Unknown')} | {meta.get('bank', 'Unknown')} ({len(items)}) ==="
            )
            for it in items:
                lines_out.append(f"[{it['status']}] {it['card']}")
            lines_out.append("")
    elif mode == "bin_info":
        filename = "bin_country_bank_report.txt"
        lines_out.append("BIN | COUNTRY | BANK | TOTAL | LIVE | EXPIRED | DEAD")
        lines_out.append("-" * 75)
        for b, items in by_bin.items():
            meta = bin_meta.get(b, {})
            live_c = sum(1 for x in items if x["status"] == "LIVE")
            exp_c = sum(1 for x in items if x["status"] == "EXPIRED")
            dead_c = len(items) - live_c - exp_c
            lines_out.append(
                f"{b} | {meta.get('country', 'Unknown')} ({meta.get('country_code', 'XX')}) | "
                f"{meta.get('bank', 'Unknown')} | {len(items)} | {live_c} | {exp_c} | {dead_c}"
            )

    content = "\n".join(lines_out) if lines_out else "No matching records found."
    buf = io.BytesIO(content.encode("utf-8"))
    buf.name = filename
    return buf
