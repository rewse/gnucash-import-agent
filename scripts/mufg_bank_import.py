#!/usr/bin/env python3
"""MUFG Bank Statement Importer

Usage:
1. Copy raw data from browser eval into raw.txt
2. Set MANUAL_OVERRIDES for any transactions that need custom accounts/descriptions
3. Run: python3 scripts/mufg_bank_import.py review
4. Run: python3 scripts/mufg_bank_import.py sql
"""

import json
import os
import re
import sys
import unicodedata
import uuid
from datetime import date
from pathlib import Path


def find_project_root():
    configured_root = os.environ.get("GNUCASH_IMPORT_ROOT")
    candidates = [Path(configured_root)] if configured_root else []
    candidates.extend([Path.cwd(), Path(__file__).resolve().parent.parent])
    for candidate in candidates:
        if (candidate / ".agents/skills/gnucash-import").is_dir():
            return candidate
    raise FileNotFoundError(
        "Cannot find the repository root. Run from the repository root or set GNUCASH_IMPORT_ROOT."
    )


PROJECT_ROOT = find_project_root()
ACCOUNTS_FILE = (
    PROJECT_ROOT / ".agents/skills/gnucash-import/references/account-guid-cache.json"
)


def load_accounts():
    with open(ACCOUNTS_FILE) as account_file:
        data = json.load(account_file)
    raw_accounts = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(raw_accounts, dict):
        raise ValueError("Malformed account GUID cache.")  # noqa: TRY004 a malformed cache file is bad data, and tests expect ValueError
    accounts = {}
    for path, value in raw_accounts.items():
        if (
            not isinstance(path, str)
            or not isinstance(value, str)
            or len(value) != 32
            or any(character not in "0123456789abcdef" for character in value)
        ):
            raise ValueError("Malformed account GUID cache.")
        accounts[path.replace("Root Account:", "")] = value
    return accounts


ACCOUNTS = load_accounts()


def get_guid(path):
    return ACCOUNTS.get(path) or ACCOUNTS.get("Root Account:" + path)


PERSONAL_FILE = PROJECT_ROOT / ".agents/skills/gnucash-import/references/personal.json"


def _personal_error(key):
    suffix = "" if key == "personal.json" else f" {key}"
    return f"MUFG Bank: malformed personal.json{suffix}"


def _is_nonempty_string(value):
    return isinstance(value, str) and bool(value.strip())


def _is_safe_identity_match(value):
    if not _is_nonempty_string(value):
        return False
    normalized = "".join(value.split())
    markers = ("ことら送金", "振込")
    return len(normalized) >= 3 and not any(normalized in marker for marker in markers)


def load_personal_rules(source_name):
    if not PERSONAL_FILE.exists():
        return {}, None
    try:
        with open(PERSONAL_FILE) as personal_file:
            settings = json.load(personal_file)
    except (OSError, json.JSONDecodeError):
        return {}, _personal_error("personal.json")
    if not isinstance(settings, dict):
        return {}, _personal_error("personal.json")
    transfer_rules = settings.get("transfer_rules", {})
    if not isinstance(transfer_rules, dict):
        return {}, _personal_error("transfer_rules")
    rules = transfer_rules.get(source_name, {})
    source_key = f"transfer_rules.{source_name}"
    if not isinstance(rules, dict):
        return {}, _personal_error(source_key)
    for rule_name in rules:
        if rule_name != "self_transfer":
            return {}, _personal_error(f"{source_key}.{rule_name}")
    if "self_transfer" not in rules:
        return {}, None
    rule = rules["self_transfer"]
    key_prefix = f"{source_key}.self_transfer"
    if not isinstance(rule, dict):
        return {}, _personal_error(key_prefix)
    unexpected_fields = set(rule) - {"account", "contains"}
    if unexpected_fields:
        field = min(unexpected_fields)
        return {}, _personal_error(f"{key_prefix}.{field}")
    for field in ("account", "contains"):
        if field not in rule or not _is_nonempty_string(rule[field]):
            return {}, _personal_error(f"{key_prefix}.{field}")
    if not _is_safe_identity_match(rule["contains"]):
        return {}, _personal_error(f"{key_prefix}.contains")
    account = get_guid(rule["account"])
    if account is None:
        return {}, _personal_error(f"{key_prefix}.account")
    return {"self_transfer": {"account": account, "contains": rule["contains"]}}, None


PERSONAL_RULES, PERSONAL_RULE_ERROR = load_personal_rules("mufg_bank")


SOURCE_ACCOUNT = get_guid("Assets:JPY - Current Assets:Banks:MUFG Bank")
INTEREST = get_guid("Income:Interest Income")
PROPERTY_INS = get_guid("Expenses:Insurances:Property Insurances")

JPY_CURRENCY = "a77d4ee821e04f02bb7429e437c645e4"

ACCOUNT_NAMES = {
    INTEREST: "Income:Interest Income",
    PROPERTY_INS: "Expenses:Insurances:Property Insurances",
}

# ============================================================
# Statement data loading
# ============================================================
RAW_DATA_FILE = "raw.txt"


# Bidirectional formatting characters can reorder review table columns.
BIDI_CONTROLS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


def strip_control_characters(text):
    """Remove control characters other than tab and newline.

    Statement text is echoed into SQL comments, where PostgreSQL ends a
    comment at a carriage return, and into the review table, where terminal
    escapes can rewrite rows. Stripping at load time keeps both identical.
    """
    return "".join(
        character
        for character in text
        if character in "\t\n"
        or (unicodedata.category(character) != "Cc" and character not in BIDI_CONTROLS)
    )


def load_raw_data(file_name=RAW_DATA_FILE, environment_variable="GNUCASH_RAW_DATA"):
    """Read statement data from a UTF-8 file next to this script.

    Keep statement text out of Python source: a triple quote or escape
    sequence in a merchant name would otherwise run as code or change bytes.
    The environment variable, when set, names the file to read instead.
    """
    configured = os.environ.get(environment_variable)
    path = (
        Path(configured)
        if configured
        else Path(__file__).resolve().with_name(file_name)
    )
    try:
        # newline="" keeps a carriage return inside a field from splitting a row.
        with open(path, encoding="utf-8-sig", newline="") as raw_file:
            text = raw_file.read()
    except FileNotFoundError:
        return ""
    return strip_control_characters(text.replace("\r\n", "\n"))


# ============================================================
# Statement data: write it to raw.txt next to this script, or set
# GNUCASH_RAW_DATA to the file path. Never paste statement text here.
# ============================================================
RAW_DATA = load_raw_data()

# ============================================================
# EDIT BELOW: Manual overrides by ID (1-based)
# Format: ID: (ACCOUNT_GUID, 'Description') or ID: (ACCOUNT_GUID, None)
# ============================================================
MANUAL_OVERRIDES = {}


def parse_amount(s):
    """Parse amount string like '129,052 円' to int."""
    s = s.strip()
    if not s:
        return 0
    return int(re.sub(r"[,\s円]", "", s))


def check_field_count(line_number, parts, expected):
    """Exit when a row does not have one of the expected field counts.

    A tab or newline inside a statement field would otherwise shift columns
    or split the row. The error omits the row because it comes from
    statement data.
    """
    if len(parts) not in expected:
        print(
            f"Error: line {line_number} has {len(parts)} tab-separated fields; "
            f"expected {' or '.join(str(count) for count in expected)}.",
            file=sys.stderr,
        )
        sys.exit(1)


def parse_transactions(raw_data):
    transactions = []
    year = None
    for line_number, line in enumerate(raw_data.strip().split("\n"), 1):
        line = line.rstrip()
        if not line or line == "メモ内容":
            continue
        m = re.match(r"(\d{4})年", line)
        if m:
            year = int(m.group(1))
            continue
        m = re.match(r"(\d{1,2})/(\d{1,2})\t", line)
        if m and year:
            parts = line.split("\t")
            # date, withdrawal, deposit, description, balance, [memo]
            check_field_count(line_number, parts, (5, 6))
            month, day = int(m.group(1)), int(m.group(2))
            withdrawal = parse_amount(parts[1]) if len(parts) > 1 else 0
            deposit = parse_amount(parts[2]) if len(parts) > 2 else 0
            desc = parts[3].strip() if len(parts) > 3 else ""
            amount = deposit - withdrawal
            transactions.append(
                {
                    "date": date(year, month, day),
                    "amount": amount,
                    "desc": desc,
                }
            )
    return transactions


def get_transaction_info(idx, tx):
    if idx in MANUAL_OVERRIDES:
        return MANUAL_OVERRIDES[idx]
    desc = tx["desc"]
    if "利息" in desc:
        return INTEREST, None
    if "メイジヤスダセイメイ" in desc:
        return PROPERTY_INS, None
    if "ラクテンソンガイホケン" in desc:
        return PROPERTY_INS, None
    is_transfer = "振込" in desc or "ことら送金" in desc
    rule = PERSONAL_RULES.get("self_transfer")
    if is_transfer and PERSONAL_RULE_ERROR:
        raise ValueError(PERSONAL_RULE_ERROR)
    if is_transfer and rule and rule["contains"] in desc:
        return rule["account"], None
    if is_transfer:
        raise ValueError(
            "MUFG Bank: missing personal.json transfer_rules.mufg_bank.self_transfer"
        )
    raise ValueError(f"Unknown transaction type at ID {idx}: {desc}")


def output_review(transactions):
    print(
        f"{'ID':<4} {'Date':<14} {'Desc':<55} {'Transfer':<40} {'Increase':>10} {'Decrease':>10}"
    )
    print("-" * 136)
    prev_date = None
    for idx, tx in enumerate(transactions, 1):
        if prev_date and prev_date != tx["date"]:
            print("-" * 136)
        prev_date = tx["date"]
        account, _ = get_transaction_info(idx, tx)
        weekday = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        date_str = f"{tx['date']} {weekday[tx['date'].weekday()]}"
        transfer = ACCOUNT_NAMES.get(account, account or "")
        inc = f"¥{tx['amount']:,}" if tx["amount"] > 0 else ""
        dec = f"¥{abs(tx['amount']):,}" if tx["amount"] < 0 else ""
        print(
            f"{idx:<4} {date_str:<14} {tx['desc']:<55} {transfer:<40} {inc:>10} {dec:>10}"
        )


def output_sql(transactions):
    print("BEGIN;")
    print()
    total = len(transactions)
    for idx, tx in enumerate(transactions, 1):
        account, description = get_transaction_info(idx, tx)
        tx_guid = uuid.uuid4().hex
        s1_guid = uuid.uuid4().hex
        s2_guid = uuid.uuid4().hex
        reverse_idx = total - idx + 1
        minutes, seconds = divmod(reverse_idx, 60)
        date_str = f"{tx['date']} 00:{minutes:02d}:{seconds:02d}"
        desc_sql = (
            f"'{description.replace(chr(39), chr(39) * 2)}'" if description else "NULL"
        )
        print(
            "INSERT INTO transactions (guid, currency_guid, num, post_date, enter_date, description)"
        )
        print(
            f"VALUES ('{tx_guid}', '{JPY_CURRENCY}', '', '{date_str}', NOW(), {desc_sql});"
        )
        print(
            "INSERT INTO splits (guid, tx_guid, account_guid, memo, action, reconcile_state, reconcile_date, value_num, value_denom, quantity_num, quantity_denom, lot_guid)"
        )
        print(
            f"VALUES ('{s1_guid}', '{tx_guid}', '{SOURCE_ACCOUNT}', '', '', 'c', NULL, {tx['amount']}, 1, {tx['amount']}, 1, NULL);"
        )
        print(
            "INSERT INTO splits (guid, tx_guid, account_guid, memo, action, reconcile_state, reconcile_date, value_num, value_denom, quantity_num, quantity_denom, lot_guid)"
        )
        print(
            f"VALUES ('{s2_guid}', '{tx_guid}', '{account}', '', '', 'c', NULL, {-tx['amount']}, 1, {-tx['amount']}, 1, NULL);"
        )
        print()
    print("COMMIT;")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("review", "sql"):
        print("Usage: python3 mufg_bank_import.py [review|sql]", file=sys.stderr)
        sys.exit(1)
    if not RAW_DATA.strip():
        print(
            "Error: statement data is empty. Write it to raw.txt next to this script or set GNUCASH_RAW_DATA.",
            file=sys.stderr,
        )
        sys.exit(1)
    transactions = parse_transactions(RAW_DATA)
    if sys.argv[1] == "review":
        output_review(transactions)
    else:
        output_sql(transactions)


if __name__ == "__main__":
    main()
