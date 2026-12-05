from __future__ import annotations

import ast
import importlib.util
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


class ImportRegressionTest(unittest.TestCase):
    def _import_script(
        self,
        source_slug: str,
        personal: dict[str, Any] | None = None,
        extra_accounts: set[str] | None = None,
    ) -> Any:
        script_path = SCRIPTS / f"{source_slug}_import.py"
        tree = ast.parse(script_path.read_text())
        paths = {
            node.args[0].value
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "get_guid"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        }
        paths.update(extra_accounts or set())
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        project_root = Path(temporary.name)
        references = project_root / ".agents/skills/gnucash-import/references"
        references.mkdir(parents=True)
        accounts = {
            path: f"{index + 1:032x}" for index, path in enumerate(sorted(paths))
        }
        (references / "account-guid-cache.json").write_text(
            json.dumps({"accounts": accounts})
        )
        if personal is not None:
            (references / "personal.json").write_text(json.dumps(personal))
        spec = importlib.util.spec_from_file_location(
            f"regression_{source_slug}_{id(temporary)}", script_path
        )
        assert spec is not None
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        with patch.dict(os.environ, {"GNUCASH_IMPORT_ROOT": str(project_root)}):
            spec.loader.exec_module(module)
        return module

    @staticmethod
    def _personal_settings() -> dict[str, Any]:
        return {
            "accounts": {
                "pasmo": {
                    "shopping": "Expenses:Foods:Dining",
                    "source": "Assets:JPY - Current Assets:Prepaid:PASMO Example",
                }
            },
            "nearest_station": "例駅A",
        }

    def test_amazon_gc_sql_preserves_same_day_source_order(self):
        module = self._import_script("amazon_gc")
        transactions = [
            {
                "date": datetime(2026, 9, 17),
                "desc": "Amazon.co.jpの注文に適用されたギフトカード 111",
                "total_amount": -100,
                "splits": [{"account": next(iter(module.ACCOUNTS)), "amount": -100}],
            },
            {
                "date": datetime(2026, 9, 17),
                "desc": "Amazon.co.jpの注文に適用されたギフトカード 222",
                "total_amount": -200,
                "splits": [{"account": next(iter(module.ACCOUNTS)), "amount": -200}],
            },
        ]
        output = StringIO()
        with redirect_stdout(output):
            module.output_sql(transactions)
        sql = output.getvalue()
        first_transaction = sql.index("-- Transaction 1:")
        first_timestamp = sql.index("2026-09-17 12:00:02")
        second_transaction = sql.index("-- Transaction 2:")
        second_timestamp = sql.index("2026-09-17 12:00:01")
        self.assertLess(first_transaction, first_timestamp)
        self.assertLess(first_timestamp, second_transaction)
        self.assertLess(second_transaction, second_timestamp)

    def test_sbi_securities_usd_cash_ignores_non_usd_rows(self):
        module = self._import_script("sbi_securities")
        fields = [
            "2026/09/01",
            "入金",
            "分配金",
            "米ドル",
            "QQQ 銘柄名:EXAMPLE",
            "-",
            "12.34",
            "2026/09/02",
            "出金",
            "-",
            "-",
            "入出金振替",
            "999,999",
            "-",
        ]

        for newline in ("\n", "\r\n"):
            with self.subTest(newline=repr(newline)):
                transactions = module.parse_usd_cash((newline * 2).join(fields))

                self.assertEqual(1, len(transactions))
                self.assertEqual(12.34, transactions[0]["amount"])
                self.assertEqual("分配金", transactions[0]["category"])

    def test_sompo_japan_dc_maps_old_and_new_fund_names_to_current_account(self):
        expected = (
            "Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities:"
            "One Japan Stock Index Fund <DC Pension>"
        )
        module = self._import_script("sompo_japan_dc", extra_accounts={expected})
        expected_guid = module.get_guid(expected)
        self.assertIsNotNone(expected_guid)

        for fund_name in (
            "ＤＩＡＭ国内株式インデックス",
            "Ｏｎｅ国内株式インデックス",
        ):
            with self.subTest(fund_name=fund_name):
                transaction = module.parse_transactions(
                    f"2026/09/01\t2026/09/02\t{fund_name}\t500\t7.7000\t3,850\t買 掛金"
                )[0]
                self.assertEqual(
                    (expected_guid, None),
                    module.get_transaction_info(1, transaction),
                )

    SOMPO_DC = "Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities"

    def test_sompo_japan_dc_maps_tawara_funds(self):
        topix = f"{self.SOMPO_DC}:Tawara No-Load TOPIX"
        developed = f"{self.SOMPO_DC}:Tawara No-Load Developed Countries Stock"
        module = self._import_script(
            "sompo_japan_dc", extra_accounts={topix, developed}
        )
        for fund_name, path in (
            ("たわらノーロード　ＴＯＰＩＸ", topix),
            ("たわらノーロード　先進国株式", developed),
        ):
            with self.subTest(fund_name=fund_name):
                tx = module.parse_transactions(
                    f"2026/10/01\t2026/10/02\t{fund_name}\t300,000\t3.0864\t925,920\t買 ｽｲｯﾁﾝｸﾞ"
                )[0]
                self.assertEqual("buy", tx["side"])
                self.assertEqual(
                    (module.get_guid(path), None), module.get_transaction_info(1, tx)
                )

    def test_sompo_japan_dc_sell_row_reverses_signs(self):
        fund = f"{self.SOMPO_DC}:One Japan Stock Index Fund <DC Pension>"
        module = self._import_script(
            "sompo_japan_dc", extra_accounts={fund, self.SOMPO_DC}
        )
        self.assertIsNotNone(module.SOURCE_ACCOUNT)
        transactions = module.parse_transactions(
            "2026/09/25\t2026/10/01\tＯｎｅ国内株式インデックス\t123,456\t7.5000\t925,920\t売 ｽｲｯﾁﾝｸﾞ"
        )
        self.assertEqual("sell", transactions[0]["side"])
        output = StringIO()
        with redirect_stdout(output):
            module.output_sql(transactions)
        sql = output.getvalue()
        self.assertIn(
            f"'{module.get_guid(fund)}', '', '', 'c', NULL, -925920, 1, -1234560000, 10000, NULL",
            sql,
        )
        self.assertIn(
            f"'{module.SOURCE_ACCOUNT}', '', '', 'c', NULL, 925920, 1, 925920, 1, NULL",
            sql,
        )
        self.assertIn("'2026-10-01 00:00:01'", sql)

    def test_sompo_japan_dc_rejects_unknown_transaction_type(self):
        module = self._import_script("sompo_japan_dc")
        stderr = StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            module.parse_transactions(
                "2026/09/25\t2026/10/01\tExample Fund\t1\t1.0\t1\t解約 ﾃｽﾄ"
            )
        self.assertEqual(1, raised.exception.code)
        self.assertNotIn("解約", stderr.getvalue())
        self.assertNotIn("Example Fund", stderr.getvalue())

    def test_sompo_japan_dc_stops_when_fund_account_is_missing(self):
        module = self._import_script("sompo_japan_dc")
        tx = module.parse_transactions(
            "2026/10/28\t2026/10/30\tたわらノーロード　先進国株式\t10,000\t4.9000\t49,000\t買 掛金"
        )[0]
        with self.assertRaisesRegex(ValueError, "missing from the account cache"):
            module.get_transaction_info(1, tx)

    def test_lumine_confirmed_csv_skips_refunded_and_note_rows(self):
        module = self._import_script("lumine_card")
        raw = (
            "ご利用年月日,ご利用箇所,ご利用額,払戻額,ご請求額（うち手数料・利息）,支払区分（回数）,今回回数,今回ご請求額・弁済金（うち手数料・利息）,現地通貨額,通貨略称,換算レート\n"
            '2099/07/30,えきねっと,"1,111","1,111",0,１回払,,0,,   ,\n'
            '2099/07/30,えきねっと,"1,111",,"1,111",１回払,,"1,111",,   ,\n'
            '2099/07/30,えきねっと,"-1,111",,0,,,0,,   ,\n'
            '2099/07/30,えきねっと,"1,111",2099/07/30,えきねっと,"1,111",0,払戻しの場合は、ご相殺いたします。'
        )
        transactions = module.parse_transactions(raw)
        self.assertEqual([tx["amount"] for tx in transactions], [-1111])

    def test_ana_confirmed_fee_rows_use_pay_amount(self):
        module = self._import_script("ana_super_flyers_gold_card")
        raw = (
            "\t99/05/24\tEXAMPLE BANK (BANGKOK )\t11,111\t１\t１\t\t６月　１日繰上返済期間　８日利息　８日分\t\n"
            "\t99/05/24\tＡＴＭ利用手数料　海外キャッシング\t\t\t\t220\t\t\n"
            "\t99/06/15\tゴールドカード年会費\t\t\t\t3,333\t（うち消費税等３０３円）\t\n"
            "#\t99/05/26\tMRT-BEM (BANGKOK )\t172\t１\t１\t172\t34.00\tTHB\t5.0711\t05 27\t◎"
        )
        transactions = module.parse_transactions(raw)
        self.assertEqual(
            [tx["amount"] for tx in transactions], [-11111, -220, -3333, -172]
        )
        self.assertEqual(transactions[3]["remarks"], "34.00 THB")

    def test_amazon_mastercard_maps_revolut_top_up(self):
        module = self._import_script("amazon_mastercard_gold")
        raw = "\t99/08/03\tＲ　　　　　　＊＊９９９９＊\t1,234\t１\t１\t1,234\t\t"
        transactions = module.parse_transactions(raw)
        self.assertEqual(
            module.get_transaction_info(1, transactions[0]), (module.REVOLUT, None)
        )

    def test_sbi_shinsei_usd_rows_use_jpy_quantity_for_jpy_accounts(self):
        module = self._import_script("sbi_shinsei_bank")
        raw = (
            "USD\t2099/09/01\t税引前利息\t\t4.79\nUSD\t2099/09/18\t円普通預金\t100.00\t"
        )
        transactions = module.parse_transactions(raw)
        module.JPY_QUANTITIES = {1: 765, 2: 15692}
        output = StringIO()
        with redirect_stdout(output):
            module.output_sql(transactions)
        sql = output.getvalue()
        self.assertIn(", 'c', NULL, -479, 100, -765, 1, NULL);", sql)
        self.assertIn(", 'c', NULL, 10000, 100, 15692, 1, NULL);", sql)
        module.JPY_QUANTITIES = {}
        with self.assertRaises(ValueError), redirect_stdout(StringIO()):
            module.output_sql(transactions)

    def test_luxury_kddi_landline_absorbs_variable_amount(self):
        module = self._import_script("luxury_card_mastercard_titanium")
        splits = module.kddi_splits(5846)
        self.assertEqual([amount for _, amount, _ in splits], [4454, 1392])
        with self.assertRaises(ValueError):
            module.kddi_splits(4000)

    @staticmethod
    def _revolut_rows(transactions: list[dict[str, Any]]) -> list[tuple[str, str, int]]:
        return [
            (tx["date"].strftime("%Y-%m-%d"), tx["merchant"], tx["amount"])
            for tx in transactions
        ]

    def test_revolut_parses_date_and_amount_from_end_of_line(self):
        module = self._import_script("revolut")
        transactions = module.parse_transactions(
            "2030年3月\n"
            "Apple Pay経由でチャージされました 2030年3月26日 14:40 +￥30,000.00\n"
            "Example Service 2030年3月26日 13:40 -￥6,256.00 -$39.99\n"
            "Example Shop 2030年3月25日 9:05 -￥1,234.56 -€7.50\n"
            "Example Refund 2030年3月24日 10:00 ￥0.00\n"
        )
        self.assertEqual(
            [
                ("2030-03-26", "Apple Pay経由でチャージされました", 30000),
                ("2030-03-26", "Example Service", -6256),
                ("2030-03-25", "Example Shop", -1234),
            ],
            self._revolut_rows(transactions),
        )

    def test_revolut_short_date_uses_month_and_day(self):
        module = self._import_script("revolut")
        (transaction,) = module.parse_transactions(
            "Example Market 4月3日 15:21 -￥2,060.00 -$12.96\n"
        )
        self.assertEqual(
            (4, 3, "Example Market", -2060),
            (
                transaction["date"].month,
                transaction["date"].day,
                transaction["merchant"],
                transaction["amount"],
            ),
        )

    def test_revolut_merchant_text_does_not_change_amount_date_or_status(self):
        module = self._import_script("revolut")
        transactions = module.parse_transactions(
            "Example +￥1 Market 2030年3月26日 13:40 -￥6,256.00\n"
            "Example 2030年1月1日 Market 2030年3月26日 13:40 -￥6,256.00\n"
            "Example 1月1日 Market 2030年3月26日 13:40 -￥6,256.00 -$39.99\n"
            "Example 失敗しました Market 2030年3月26日 13:40 -￥6,256.00\n"
            "Example 12:00 Market 2030年3月26日 13:40 -￥6,256.00\n"
            "Example -$5.00 Market 2030年3月26日 13:40 -￥6,256.00\n"
        )
        self.assertEqual(
            [
                ("2030-03-26", "Example +￥1 Market", -6256),
                ("2030-03-26", "Example 2030年1月1日 Market", -6256),
                ("2030-03-26", "Example 1月1日 Market", -6256),
                ("2030-03-26", "Example 失敗しました Market", -6256),
                ("2030-03-26", "Example 12:00 Market", -6256),
                ("2030-03-26", "Example -$5.00 Market", -6256),
            ],
            self._revolut_rows(transactions),
        )

    def test_revolut_skips_rows_with_unsuccessful_status(self):
        module = self._import_script("revolut")
        transactions = module.parse_transactions(
            "Apple Pay経由でチャージされました 失敗しました · 2030年3月26日 14:39 +￥30,000.00\n"
            "Example Shop 取り消されました · 2030年3月26日 14:38 -￥500.00 -$3.00\n"
            "Example Shop 却下されました · 3月26日 14:37 -￥500.00\n"
            "Example Market 2030年3月26日 14:36 -￥700.00\n"
        )
        self.assertEqual(
            [("2030-03-26", "Example Market", -700)],
            self._revolut_rows(transactions),
        )

    def test_revolut_rejects_unknown_status_and_unrecognized_lines(self):
        module = self._import_script("revolut")
        valid = "Example Market 2030年3月26日 14:36 -￥700.00"
        for row in (
            "Example Shop 保留中 · 2030年3月26日 14:38 -￥500.00",
            "Example Shop 2030年3月26日 -￥500.00",
            "Example Shop 2030年3月26日 14:38 -￥500.00 trailing",
            "Example Shop",
        ):
            with self.subTest(row=row):
                with (
                    redirect_stderr(StringIO()) as stderr,
                    self.assertRaises(SystemExit),
                ):
                    module.parse_transactions(valid + "\n" + row + "\n")
                self.assertIn("line 2", stderr.getvalue())
                self.assertNotIn("Example", stderr.getvalue())

    def test_luxury_merchant_text_does_not_change_date_or_amount(self):
        module = self._import_script("luxury_card_mastercard_titanium")
        transactions = module.parse_transactions(
            "EXAMPLE 99.01.01 1回払い 1円 SHOP 99.08.13 1回払い 2,345円\n"
            "EXAMPLE STORE 99.09.12 1回払い お支払い方法変更可能 321円\n"
        )
        self.assertEqual(
            [
                ("2099-08-13", "EXAMPLE 99.01.01 1回払い 1円 SHOP", -2345),
                ("2099-09-12", "EXAMPLE STORE", -321),
            ],
            [
                (tx["date"].isoformat(), tx["merchant"], tx["amount"])
                for tx in transactions
            ],
        )

    def test_suica_parses_bus_rows(self):
        module = self._import_script("suica", self._personal_settings())
        transaction = module.parse_transactions("08/26 ﾊﾞｽ等 都電都Ｂ -210")[0]
        self.assertEqual("ﾊﾞｽ等", transaction["type"])
        self.assertEqual("都電都Ｂ", transaction["station1"])
        self.assertEqual(-210, transaction["amount"])
        self.assertEqual(
            (module.TRANSIT_ACCOUNT, "Toei Bus"),
            module.get_transaction_info([transaction], 1, transaction),
        )
        self.assertEqual("バス 都電都Ｂ", module.get_purpose(transaction))

    def test_transit_company_detection_checks_both_endpoints(self):
        for source_slug in ("pasmo", "suica"):
            module = self._import_script(source_slug, self._personal_settings())
            for station1, station2 in (
                ("西新宿", "Example"),
                ("Example", "外苑前"),
                ("Example", "表参道"),
                ("Example", "例駅A"),
            ):
                with self.subTest(
                    source_slug=source_slug, station1=station1, station2=station2
                ):
                    self.assertEqual(
                        "Tokyo Metro",
                        module.get_railway_company(station1, station2),
                    )

    def test_amazon_point_manual_overrides_apply_to_review_and_sql(self):
        module = self._import_script(
            "amazon_point", extra_accounts={"Expenses:Example Override"}
        )
        override_guid = module.ACCOUNTS["Expenses:Example Override"]
        raw = "2030/01/02\tExample purchase\t利用\t-10\tExpenses:Supplies\n"
        module.MANUAL_OVERRIDES[1] = ("Expenses:Example Override", "Example override")

        review = StringIO()
        with redirect_stdout(review):
            module.output_review(module.parse_transactions(raw))
        sql = StringIO()
        with redirect_stdout(sql):
            module.output_sql(module.parse_transactions(raw))

        self.assertIn("Expenses:Example Override", review.getvalue())
        self.assertIn("Example override", review.getvalue())
        self.assertIn(f"'{override_guid}'", sql.getvalue())
        self.assertIn("NOW(), 'Example override');", sql.getvalue())
        self.assertNotIn("'None'", sql.getvalue())

    def test_manual_overrides_show_booked_account_in_review(self):
        statement_account = "Expenses:Example Statement"
        override_account = "Expenses:Example Override"
        cases = (
            ("ana_mileage_club", f"2030/01/02\tExample\t-10\t{statement_account}\n"),
            ("ana_sky_coin", f"2030/01/02\tExample\t-10\t{statement_account}\n"),
            ("bic_point", f"2030/01/02\tUse\tExample\t-10\t{statement_account}\n"),
            (
                "yodobashi_gold_point",
                f"2030/01/02\tUse\tExample\t-10\t{statement_account}\n",
            ),
        )
        for source_slug, raw in cases:
            with self.subTest(source_slug=source_slug):
                module = self._import_script(
                    source_slug, extra_accounts={statement_account, override_account}
                )
                override_guid = module.ACCOUNTS[override_account]
                module.MANUAL_OVERRIDES[1] = (override_guid, "Example override")
                transactions = module.parse_transactions(raw)

                review = StringIO()
                with redirect_stdout(review):
                    module.output_review(transactions)
                sql = StringIO()
                with redirect_stdout(sql):
                    module.output_sql(transactions)

                self.assertIn(override_account, review.getvalue())
                self.assertNotIn(statement_account, review.getvalue())
                self.assertIn(f"'{override_guid}'", sql.getvalue())

    def test_sbi_usd_stock_review_shows_fund_account_and_rejects_unknown_ticker(
        self,
    ):
        fund_prefix = "Assets:USD - Current Assets:Securities:SBI Securities:Entertainment Account"
        module = self._import_script(
            "sbi_securities",
            extra_accounts={
                f"{fund_prefix}:Invesco QQQ Trust Series 1",
                f"{fund_prefix}:Vanguard Information Technology Index Fund ETF",
            },
        )
        override_guid = module.get_guid(module.FUND_MAP_USD["VGT"])
        module.MANUAL_OVERRIDES_USD_STOCK[1] = (override_guid, "Example override")
        transactions = module.parse_usd_stock(
            "2030/01/02\tQQQ\t売却\t1\t500.00\t2.50\t0.25\t497.25\n"
        )

        review = StringIO()
        with redirect_stdout(review):
            module.review_usd_stock(transactions)
        self.assertIn(module.ACCOUNT_NAMES[override_guid], review.getvalue())

        module.MANUAL_OVERRIDES_USD_STOCK.clear()
        unknown = module.parse_usd_stock(
            "2030/01/02\tXXXX\t売却\t1\t500.00\t2.50\t0.25\t497.25\n"
        )
        with redirect_stdout(StringIO()), self.assertRaises(ValueError):
            module.review_usd_stock(unknown)

    def test_review_rejects_unresolved_statement_account_paths(self):
        cases = (
            (
                "amazon_gc",
                "2030年1月2日\tExample order\t-￥100\t￥900\tExpenses:Example Unresolved\tItem\n",
            ),
            (
                "amazon_point",
                "2030/01/02\tExample purchase\t利用\t-10\tExpenses:Example Unresolved\n",
            ),
        )
        for source_slug, raw in cases:
            with self.subTest(source_slug=source_slug):
                module = self._import_script(source_slug)
                transactions = module.parse_transactions(raw)
                with (
                    redirect_stdout(StringIO()),
                    redirect_stderr(StringIO()) as stderr,
                    self.assertRaises(SystemExit),
                ):
                    module.output_review(transactions)
                self.assertNotIn("Example Unresolved", stderr.getvalue())

    def test_tab_separated_parsers_reject_unexpected_field_counts(self):
        account = "Expenses:Example Account"
        foreign = "\t16.00\tUSD\t154.250\t01 02"
        # (source, parser, valid rows, rows with a missing or an extra field)
        cases = (
            (
                "amazon_gc",
                "parse_transactions",
                (
                    f"2030年1月2日\tExample order\t-￥100\t￥900\t{account}",
                    f"2030年1月2日\tExample order\t-￥100\t￥900\t{account}\tItem",
                ),
                (
                    "2030年1月2日\tExample order\t-￥100\t￥900",
                    f"2030年1月2日\tExample order\t-￥100\t￥900\t{account}\tItem\tX",
                ),
            ),
            (
                "amazon_mastercard_gold",
                "parse_transactions",
                (
                    "\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000",
                    "\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000\tExample",
                    f"\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000{foreign}",
                    "30/01/02\tExample Shop\tExample User\t1回払い\t\t30/02\t912",
                ),
                (
                    "\t30/01/02\tExample Shop\t1,000\t１\t１",
                    "\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000\tExample\tX",
                    f"\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000{foreign}\tX",
                ),
            ),
            (
                "amazon_point",
                "parse_transactions",
                (f"2030/01/02\tExample\tUse\t-10\t{account}",),
                (
                    "2030/01/02\tExample\tUse\t-10",
                    f"2030/01/02\tExample\tUse\t-10\t{account}\tX",
                ),
            ),
            (
                "ana_mileage_club",
                "parse_transactions",
                (f"2030/01/02\tExample\t10\t{account}",),
                ("2030/01/02\tExample\t10", f"2030/01/02\tExample\t10\t{account}\tX"),
            ),
            (
                "ana_sky_coin",
                "parse_transactions",
                (f"2030/01/02\tExample\t10\t{account}",),
                ("2030/01/02\tExample\t10", f"2030/01/02\tExample\t10\t{account}\tX"),
            ),
            (
                "ana_super_flyers_gold_card",
                "parse_transactions",
                (
                    "#\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000",
                    "\t30/01/02\tExample Shop\t\t\t\t1,000\tExample",
                    "B#\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000\t\t◎",
                    f"#\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000{foreign}",
                    f"#\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000{foreign}\t◎",
                    "30/01/02\tExample Shop\tExample User\t1回払い\t\t30/02\t912",
                ),
                (
                    "#\t30/01/02\tExample Shop\t1,000\t１\t１",
                    "#\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000\t\t◎\tX",
                    f"#\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000{foreign}\t◎\tX",
                ),
            ),
            (
                "bic_point",
                "parse_transactions",
                (f"2030/01/02\tUse\tExample\t-10\t{account}",),
                (
                    "2030/01/02\tUse\tExample\t-10",
                    f"2030/01/02\tUse\tExample\t-10\t{account}\tX",
                ),
            ),
            (
                "docomo_smtb_net_bank",
                "parse_transactions",
                (
                    "JPY\t2030/01/02\tExample\t100\t0",
                    "JPY\t2030/01/02\tExample\t100",
                ),
                (
                    "JPY\t2030/01/02\tExample",
                    "JPY\t2030/01/02\tExample\t100\t0\tX",
                ),
            ),
            (
                "dpoint",
                "parse_transactions",
                ("2030/01/02\tExample\t+10",),
                ("2030/01/02\tExample", "2030/01/02\tExample\t+10\tX"),
            ),
            (
                "gold_point_card_plus",
                "parse_transactions",
                (
                    # A header precedes the first row, as in the statement,
                    # because input stripping drops a leading tab on line 1.
                    "Example ご利用分\n\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000",
                    f"Example ご利用分\n\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000{foreign}",
                    "30/01/02\tExample Shop\tExample User\t1回払い\t\t30/02\t912",
                    f"30/01/02\tExample Shop\tExample User\t1回払い\t\t30/02\t912{foreign}",
                ),
                (
                    "\t30/01/02\tExample Shop\t1,000\t１\t１",
                    "\t30/01/02\tExample Shop\t1,000\t１\t１\t1,000\tX",
                    "30/01/02\tExample Shop\tExample User\t1回払い\t\t30/02",
                    "30/01/02\tExample Shop\tExample User\t1回払い\t\t30/02\t912\tX",
                ),
            ),
            (
                "hapitas",
                "parse_transactions",
                ("2030/01/02\tExample\t10",),
                ("2030/01/02\tExample", "2030/01/02\tExample\t10\tX"),
            ),
            (
                "ihg_rewards_club",
                "parse_transactions",
                (f"2030/01/02\tExample\t10\t{account}",),
                ("2030/01/02\tExample\t10", f"2030/01/02\tExample\t10\t{account}\tX"),
            ),
            (
                "jre_point",
                "parse_transactions",
                ("2030/01/02\tExample\tDetail\t+10",),
                ("2030/01/02\tExample\tDetail", "2030/01/02\tExample\tDetail\t+10\tX"),
            ),
            (
                "lumine_card",
                "parse_transactions",
                (
                    "2030\n01/02\t****-****-****-0000\tExample Shop\t1,000",
                    "2030\n01/02\tExample Shop\t1,000",
                ),
                (
                    "2030\n01/02\tExample Shop",
                    "2030\n01/02\t****-****-****-0000\tExample Shop\t1,000\tX",
                ),
            ),
            (
                "luxury_card_mastercard_titanium",
                "parse_points",
                ("2030-01\t100",),
                ("2030-01", "2030-01\t100\tX"),
            ),
            (
                "marriott_rewards",
                "parse_transactions",
                (f"2030/01/02\tExample\t10\t{account}",),
                ("2030/01/02\tExample\t10", f"2030/01/02\tExample\t10\t{account}\tX"),
            ),
            (
                "mufg_bank",
                "parse_transactions",
                (
                    "2030年\n1/2\t\t1,000 円\tExample\t50,000 円",
                    "2030年\n1/2\t\t1,000 円\tExample\t50,000 円\tExample",
                ),
                (
                    "1/2\t\t1,000 円\tExample",
                    "1/2\t\t1,000 円\tExample\t50,000 円\tExample\tX",
                ),
            ),
            (
                "paypay_card_jcb",
                "parse_transactions",
                (
                    "Example Shop\t2030年1月2日\t1,000",
                    "Example Shop 2030年1月2日 1,000円",
                ),
                (
                    "Example Shop\t2030年1月2日",
                    "Example\tShop\t2030年1月2日\t1,000",
                ),
            ),
            (
                "ponta",
                "parse_transactions",
                ("2030/01/02\tExample\tType\t+10",),
                ("2030/01/02\tExample\tType", "2030/01/02\tExample\tType\t+10\tX"),
            ),
            (
                "rakuten_super_point",
                "parse_transactions",
                ("2030/01/02\tService\tDetail\t獲得\t10\tExample",),
                (
                    "2030/01/02\tService\tDetail\t獲得\t10",
                    "2030/01/02\tService\tDetail\t獲得\t10\tExample\tX",
                ),
            ),
            (
                "sbi_shinsei_bank",
                "parse_transactions",
                (
                    "JPY\t2030/01/02\tExample\t100\t0",
                    "JPY\t2030/01/02\tExample\t100",
                ),
                (
                    "JPY\t2030/01/02\tExample",
                    "JPY\t2030/01/02\tExample\t100\t0\tX",
                ),
            ),
            (
                "sbi_securities",
                "parse_usd_stock",
                ("2030/01/02\tQQQ\t売却\t1\t500.00\t2.50\t0.25\t497.25",),
                (
                    "2030/01/02\tQQQ\t売却\t1\t500.00\t2.50\t0.25",
                    "2030/01/02\tQQQ\t売却\t1\t500.00\t2.50\t0.25\t497.25\tX",
                ),
            ),
            (
                "sompo_japan_dc",
                "parse_transactions",
                ("2030/01/02\t2030/01/03\tExample Fund\t1\t1.0\t1\t買 掛金",),
                (
                    "2030/01/02\t2030/01/03\tExample Fund\t1\t1.0\t1",
                    "2030/01/02\t2030/01/03\tExample Fund\t1\t1.0\t1\t買 掛金\tX",
                ),
            ),
            (
                "starbucks",
                "parse_transactions",
                ("Example\t¥1,000\t2030/01/02",),
                ("Example\t¥1,000", "Example\t¥1,000\t2030/01/02\tX"),
            ),
            (
                "v_point",
                "parse_transactions",
                ("2030/01/02\tExample\t10", "2030/01/02\tExample\t10\t期間限定"),
                ("2030/01/02\tExample", "2030/01/02\tExample\t10\t期間限定\tX"),
            ),
            (
                "world_of_hyatt",
                "parse_transactions",
                (f"2030/01/02\tExample\t10\t{account}",),
                ("2030/01/02\tExample\t10", f"2030/01/02\tExample\t10\t{account}\tX"),
            ),
            (
                "yodobashi_gold_point",
                "parse_transactions",
                (f"2030/01/02\tUse\tExample\t-10\t{account}",),
                (
                    "2030/01/02\tUse\tExample\t-10",
                    f"2030/01/02\tUse\tExample\t-10\t{account}\tX",
                ),
            ),
        )
        for source_slug, parser_name, valid_rows, invalid_rows in cases:
            module = self._import_script(source_slug, extra_accounts={account})
            parse = getattr(module, parser_name)
            for row in valid_rows:
                with self.subTest(source_slug=source_slug, row=row):
                    self.assertEqual(1, len(parse(row + "\n")))
            for row in invalid_rows:
                with self.subTest(source_slug=source_slug, row=row):
                    raw = valid_rows[0] + "\n" + row + "\n"
                    # The rejected row is the last line of the input.
                    line_number = raw.count("\n")
                    with (
                        redirect_stderr(StringIO()) as stderr,
                        self.assertRaises(SystemExit),
                    ):
                        parse(raw)
                    self.assertIn(f"line {line_number}", stderr.getvalue())
                    self.assertNotIn("Example", stderr.getvalue())

    def test_docomo_purpose_rows_use_purpose_source_and_skip_mirrors(self):
        module = self._import_script("docomo_smtb_net_bank")
        transactions = module.parse_transactions(
            "JPY-RESERVED\t2030/01/20\t利息\t\t100\n"
            "JPY-RESERVED\t2030/01/20\t国税\t15\t\n"
            "JPY-RESERVED\t2030/01/05\t普通　円　代表口座\t\t1000\n"
            "JPY-RESERVED\t2030/01/06\t普通　円　代表口座\t500\t\n"
            "JPY-LONGTERM\t2030/01/07\t普通　円　予備費\t300\t\n"
            "JPY-RESERVED\t2030/01/07\t普通　円　長期貯蓄\t\t300\n"
        )
        imported = [tx for tx in transactions if not module.is_skip(tx)]
        self.assertEqual(
            [
                ("JPY-RESERVED", "利息"),
                ("JPY-RESERVED", "国税"),
                ("JPY-LONGTERM", "普通 円 予備費"),
            ],
            [(tx["source"], tx["desc"]) for tx in imported],
        )
        sql = StringIO()
        with redirect_stdout(sql):
            module.output_sql(imported)
        reserved = module.SOURCE_ACCOUNTS["JPY-RESERVED"]
        longterm = module.SOURCE_ACCOUNTS["JPY-LONGTERM"]
        self.assertIn(
            f"'{reserved}', '', '', 'c', NULL, 100, 1, 100, 1", sql.getvalue()
        )
        self.assertIn(
            f"'{longterm}', '', '', 'c', NULL, -300, 1, -300, 1", sql.getvalue()
        )
        self.assertIn(
            f"'{reserved}', '', '', 'c', NULL, 300, 1, 300, 1", sql.getvalue()
        )
        self.assertNotIn(module.SOURCE_ACCOUNTS["JPY"], sql.getvalue())


if __name__ == "__main__":
    unittest.main()
