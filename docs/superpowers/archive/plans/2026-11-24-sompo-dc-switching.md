# 損保ジャパンDC スイッチング対応 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `scripts/sompo_japan_dc_import.py` が `売` 行を売却として、新ファンド2本を対応表どおりに記帳できるようにする。

**Architecture:** `parse_transactions()` が取引区分の先頭文字から売買区分 `side`（`"buy"` または `"sell"`）を決めて取引辞書に入れる。`output_sql()` は `side` が `"sell"` のとき金額と口数の符号を反転する。`get_transaction_info()` は対応する勘定がキャッシュにないとき停止する。

**Tech Stack:** Python 3 標準ライブラリ、`unittest`

**Spec:** `docs/superpowers/specs/2026-11-24-sompo-dc-switching-design.md`

## Global Constraints

- 標準ライブラリのみを使う。
- `売` と `買` のどちらでも始まらない取引区分は、推測せずエラーで停止する。エラーメッセージに明細の値を含めない。
- ファンド split は `value_denom = 1`、`quantity_denom = 10000`、移転勘定 split は denominator 1 のまま変えない。
- value と quantity の符号を split ごとに一致させる。ソース split は移転勘定 `Sompo Japan DC Securities` の1件だけとする。
- 取引の description は NULL のままとする。
- テストとリファレンスの例にはダミー値だけを使う。

## Review Focus

- `解約` など `売`・`買` 以外の取引区分の行: 明細の値を出さずに exit 1 で停止する。Task 1 の `test_sompo_japan_dc_rejects_unknown_transaction_type` で固定する。
- 新ファンドの勘定が GnuCash にまだなくキャッシュにない状態: SQL に `None` を出さずに停止する。Task 1 の `test_sompo_japan_dc_stops_when_fund_account_is_missing` で固定する。
- 売却行の SQL で、ファンド split と移転勘定 split の value と quantity の符号が逆向きになること。Task 1 の `test_sompo_japan_dc_sell_row_reverses_signs` で固定する。
- 全角スペースを含む新ファンド名: Task 1 の `test_sompo_japan_dc_maps_tawara_funds` で全角スペース入りの名前を使って固定する。
- 同じ日に売りと買いが混在する場合の同日内の順序: 既存の逆順タイムスタンプ方式を変えないので追加テストは不要。

---

### Task 1: 売却行と新ファンドへの対応

**Files:**
- Modify: `scripts/sompo_japan_dc_import.py`（`FUND_MAP`、`parse_transactions`、`get_transaction_info`、`output_review`、`output_sql`）
- Modify: `.agents/skills/gnucash-import/references/accounts/sompo-japan-dc.md`
- Test: `tests/test_import_regressions.py`

**Interfaces:**
- Produces: `parse_transactions(raw_data: str) -> list[dict]`。各辞書に既存キーと `"side": "buy" | "sell"` を持つ。
- Produces: `get_transaction_info(idx: int, tx: dict) -> tuple[str, None]`。勘定 GUID がキャッシュにないときは `ValueError("Fund account is missing from the account cache.")` を送出する。

- [ ] **Step 1: 失敗するテストを書く**

`tests/test_import_regressions.py` の `test_sompo_japan_dc_maps_old_and_new_fund_names_to_current_account` の直後に、次のクラス属性と4テストを追加する。

```python
    SOMPO_DC = "Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities"

    def test_sompo_japan_dc_maps_tawara_funds(self):
        topix = f"{self.SOMPO_DC}:Tawara No-Load TOPIX"
        developed = f"{self.SOMPO_DC}:Tawara No-Load Developed Countries Stock"
        module = self._import_script("sompo_japan_dc", extra_accounts={topix, developed})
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
```

`_import_script` はキャッシュに `get_guid("...")` の文字列リテラルだけを入れる。`FUND_MAP` と `DC` は f-string と変数なので、必要な勘定は `extra_accounts` で渡す。

- [ ] **Step 2: テストが失敗することを確認する**

Run: `python3 -m unittest tests.test_import_regressions -k sompo -v`
Expected: 新しい4テストが FAIL または ERROR（`KeyError: 'side'`、`Unknown fund`、SystemExit 未送出など）。既存の Sompo テストは PASS。

- [ ] **Step 3: スクリプトを実装する**

`scripts/sompo_japan_dc_import.py` を次のように変える。

- `FUND_MAP` に2行を追加する。キーは全角スペース入りの `"たわらノーロード　ＴＯＰＩＸ"` と `"たわらノーロード　先進国株式"`、値は `f"{DC}:Tawara No-Load TOPIX"` と `f"{DC}:Tawara No-Load Developed Countries Stock"`。
- `parse_transactions`: `tx_type.strip()` が `売` で始まれば `"sell"`、`買` で始まれば `"buy"` を `"side"` に入れる。それ以外は行番号だけを含む `f"Error: line {line_number} has an unsupported transaction type."` を stderr に出して `sys.exit(1)` する。
- `get_transaction_info`: 対応表で見つけた `get_guid(path)` が `None` なら `ValueError("Fund account is missing from the account cache.")` を送出する。
- `output_review`: `Side` 列（`Buy` または `Sell`、幅4）を `Fund` 列の前に追加する。
- `output_sql`: `sign = -1 if tx["side"] == "sell" else 1` として、ファンド split の value と quantity に `sign` を掛け、移転勘定 split には `-sign` を掛ける。

- [ ] **Step 4: テストが通ることを確認する**

Run: `python3 -m unittest tests.test_import_regressions -k sompo -v`
Expected: Sompo テストがすべて PASS。

- [ ] **Step 5: アカウントリファレンスを更新する**

`.agents/skills/gnucash-import/references/accounts/sompo-japan-dc.md` を更新する。

- `Accounts`: 新ファンド2勘定を追加し、`買` 行は移転勘定からファンドへ、`売` 行はファンドから移転勘定へ、受渡日に価値を移すと書く。
- `Statement Data`: spec の「明細の形式」にあるダミーの `売 ｽｲｯﾁﾝｸﾞ` 行と `買 ｽｲｯﾁﾝｸﾞ` 行を例に加え、取引区分の先頭文字で売買が決まること、それ以外の区分では停止することを書く。
- `Mapping`: 表に `たわらノーロード　ＴＯＰＩＸ` と `たわらノーロード　先進国株式` の2行を追加し、全取引の description が NULL であることを書く。
- `Source-specific Rules`: 売却時の符号（ファンド split は `-金額` と `-口数×10000`、移転勘定 split は `+金額`）を追記し、スイッチングは売りと買いの各行を別々の取引として記帳すると書く。

- [ ] **Step 6: リポジトリの検証を実行する**

Run:
```bash
python3 -m unittest discover -s tests -v
python3 -m compileall -q scripts .agents/skills/gnucash-import/scripts
basedpyright scripts .agents/skills/gnucash-import/scripts
uvx --with pre-commit-uv==4.3.0 pre-commit@4.6.2 run --all-files
git diff --check
```
Expected: テストが全件 PASS、compileall は出力なし、basedpyright は `0 errors`、pre-commit は全フック Passed（整形されたファイルがあれば再ステージして再実行）、`git diff --check` は出力なし。pre-commit は未追跡ファイルを見ないので、実行前に変更ファイルをステージする。

- [ ] **Step 7: spec と plan をアーカイブしてコミットする**

main に直接コミットするので、このコミットで spec と plan を `docs/superpowers/archive/` に移す。

```bash
mkdir -p docs/superpowers/archive/specs docs/superpowers/archive/plans
git add docs/superpowers/specs/2026-11-24-sompo-dc-switching-design.md docs/superpowers/plans/2026-11-24-sompo-dc-switching.md
git mv docs/superpowers/specs/2026-11-24-sompo-dc-switching-design.md docs/superpowers/archive/specs/
git mv docs/superpowers/plans/2026-11-24-sompo-dc-switching.md docs/superpowers/archive/plans/
git add scripts/sompo_japan_dc_import.py tests/test_import_regressions.py .agents/skills/gnucash-import/references/accounts/sompo-japan-dc.md
git commit -m "feat: import Sompo DC switching sells and Tawara funds"
```
