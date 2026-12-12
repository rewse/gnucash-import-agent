# GnuCash データベース操作スキル 実装計画

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** GnuCash データベースの接続、照会、書き込みを新しい `gnucash` スキルに切り出し、`gnucash-import` はそれを参照する。

**Architecture:** `.agents/skills/gnucash/` に `SKILL.md`、`references/schema.md`、`scripts/rollback_copy.py` を置く。`gnucash-import/SKILL.md` の接続、照会、書き込みの節は `../gnucash/SKILL.md` への参照と取り込み固有の追加条件に置き換える。保守者の環境には、マージ後に dotfiles の `run_install-skills.sh` から配る。

**Tech Stack:** Markdown のエージェントスキル、Python 3 標準ライブラリ、`unittest`、psql。

**Spec:** `docs/superpowers/archive/specs/2026-12-12-gnucash-skill-design.md`

## Global Constraints

- Python は標準ライブラリだけを使う。サードパーティのパッケージを追加しない。
- `gnucash` スキルはスキルのディレクトリ内で完結させ、`../` で始まるリンクやリポジトリの他の場所へのパスを書かない。
- すべての `psql` コマンドに `PGSSLMODE=verify-full` と `PGSSLROOTCERT=` をインラインで付ける。
- 照会コマンドには `PGOPTIONS='-c default_transaction_read_only=on'` を付ける。書き込みと rollback 試行のコマンドには付けない。
- 1Password の接続情報は item ID（`op://gnucash/n4k5eoi3jxo7ynmsfxisls7liu/...`）で読み、パスワードは `psql` を実行するコマンドの中でだけ読む。
- 実際の勘定科目名、金額、個人情報をスキル、テスト、コミットメッセージに書かない。
- 取り込みスクリプト、`validate_sql.py`、アカウント GUID キャッシュの形式と置き場所は変えない。
- スキル、ルール、コードコメントは英語、計画書と設計書は日本語で書く。

## Review Focus

- 全体スキルとしてコピーされた `gnucash` で手順を追う: リポジトリ外の参照がないので動く。Task 2 の `test_skill_is_self_contained` で固定する。
- 照会のつもりで書いた heredoc に INSERT が入っている: 読み取り専用設定でデータベースが拒否する。Task 2 の `test_query_commands_are_read_only` で、照会コマンドに設定があることを固定する。
- `--` 行コメントの中に `COMMIT;` があり、本当の `COMMIT;` がない SQL を rollback コピーに渡す: 拒否する。Task 1 の `test_rejects_commit_hidden_in_line_comment` で固定する。
- CR だけで改行した行コメントの後ろに `COMMIT` がある: PostgreSQL と同じく CR で行コメントが終わる扱いにして、内側のトランザクション制御として拒否する。Task 1 の `test_line_comment_ends_at_carriage_return` で固定する。
- 取り込みの途中で `gnucash` スキルを参照したときに、全体スキルの版を使う: リポジトリ内の相対パスを使う。Task 3 の `test_import_uses_repository_gnucash_skill` で固定する。

---

## File Structure

- Create: `.agents/skills/gnucash/SKILL.md`: 接続、照会、書き込み、実行後の確認、安全規則。
- Create (move): `.agents/skills/gnucash/references/schema.md`: `gnucash-import/references/gnucash-schema.md` を `git mv` する。
- Create: `.agents/skills/gnucash/scripts/rollback_copy.py`: rollback 試行用のコピーを作る。
- Create: `.claude/skills/gnucash`、`.kiro/skills/gnucash`: `../../.agents/skills/gnucash` へのシンボリックリンク。
- Create: `tests/test_rollback_copy.py`、`tests/test_gnucash_skill_docs.py`。
- Modify: `.agents/skills/gnucash-import/SKILL.md`、`tests/test_skill_docs.py`、`AGENTS.md`、`README.md`。
- Modify (dotfiles, マージ後): `run_install-skills.sh`。

### Task 1: rollback 試行用スクリプト

**Files:**
- Create: `.agents/skills/gnucash/scripts/rollback_copy.py`
- Test: `tests/test_rollback_copy.py`

**Interfaces:**
- Produces: `make_rollback(sql: str) -> str`（不正な SQL では `ValueError` を送出する）。CLI は `python3 -I .agents/skills/gnucash/scripts/rollback_copy.py SOURCE DESTINATION` で、拒否時は終了コード 1 と標準エラーへの理由を出し、`DESTINATION` を作らない。

- [ ] **Step 1: Write the failing tests**

`importlib.util.spec_from_file_location` でスクリプトを読み込み、次を検査する。

```python
def test_replaces_terminal_commit(self):
    sql = "BEGIN;\nINSERT INTO t VALUES ('a;b');\nCOMMIT;\n"
    self.assertEqual(make_rollback(sql), "BEGIN;\nINSERT INTO t VALUES ('a;b');\nROLLBACK;\n")

def test_rejects_inner_transaction_control(self):
    for keyword in ["ABORT", "BEGIN", "COMMIT", "END", "PREPARE TRANSACTION 'x'", "RELEASE s", "ROLLBACK", "SAVEPOINT s", "START TRANSACTION"]:
        with self.subTest(keyword=keyword), self.assertRaises(ValueError):
            make_rollback(f"BEGIN;\nUPDATE t SET a = 1;\n{keyword};\nCOMMIT;\n")

def test_rejects_backslash_block_comment_and_dollar_quote(self):
    for body in ["\\! id", "/* x */ UPDATE t SET a = 1", "UPDATE t SET a = $$x$$"]:
        with self.subTest(body=body), self.assertRaises(ValueError):
            make_rollback(f"BEGIN;\n{body};\nCOMMIT;\n")

def test_rejects_unterminated_quote(self): ...          # "BEGIN;\nUPDATE t SET a = 'x;\nCOMMIT;\n"
def test_rejects_missing_begin_or_commit(self): ...     # "UPDATE t SET a = 1;\nCOMMIT;\n" と "BEGIN;\nUPDATE t SET a = 1;\n"
def test_rejects_commit_hidden_in_line_comment(self): ...  # "BEGIN;\nUPDATE t SET a = 1; -- COMMIT;\n"
def test_line_comment_ends_at_carriage_return(self): ...   # "BEGIN;\n-- note\rCOMMIT;\nUPDATE t SET a = 1;\nCOMMIT;\n" を拒否
def test_literal_containing_comment_marker_is_data(self): ...  # "BEGIN;\nUPDATE t SET d = '--';\nCOMMIT;\n" を受け付ける
def test_cli_rejects_without_writing_destination(self): ...    # subprocess で終了コード 1、DESTINATION が存在しない
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests.test_rollback_copy -v`
Expected: FAIL（スクリプトが存在しない）

- [ ] **Step 3: Implement `make_rollback(sql: str) -> str` and `main(argv: list[str]) -> int`**

`gnucash-import/SKILL.md` の heredoc にある判定をそのまま関数に移す。判定順は、バックスラッシュとブロックコメント、リテラルと引用識別子と行コメント（`--[^\n\r]*`）の除去、残った引用符とドル記号、文の先頭キーワード、末尾の `COMMIT;` の順。`main` は `ValueError` を捕まえて `sys.exit` ではなく終了コードを返し、成功時だけ `DESTINATION` を UTF-8 で書く。

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest tests.test_rollback_copy -v && python3 -m compileall -q .agents/skills/gnucash/scripts && basedpyright .agents/skills/gnucash/scripts`
Expected: PASS、basedpyright のエラー 0

- [ ] **Step 5: Commit**

```bash
git add .agents/skills/gnucash/scripts/rollback_copy.py tests/test_rollback_copy.py
git commit -m "feat: add a rollback copy helper for GnuCash SQL files"
```

### Task 2: `gnucash` スキル本体

**Files:**
- Create: `.agents/skills/gnucash/SKILL.md`
- Move: `.agents/skills/gnucash-import/references/gnucash-schema.md` → `.agents/skills/gnucash/references/schema.md`
- Create: `.claude/skills/gnucash`、`.kiro/skills/gnucash`（シンボリックリンク）
- Test: `tests/test_gnucash_skill_docs.py`

**Interfaces:**
- Consumes: Task 1 の CLI（`python3 -I scripts/rollback_copy.py SOURCE DESTINATION`、スキルのディレクトリからの相対パスで書く）。
- Produces: `gnucash/SKILL.md` の節見出し `## Database connection`、`## Queries`、`## Writes`、`## Safety Rules`。Task 3 はこれらにアンカーでリンクする。

- [ ] **Step 1: Write the failing tests**

`tests/test_skill_docs.py` の `psql_commands` を `tests/skill_docs.py` に移して両テストから使う。照会コマンドは、`psql_commands` のうち `-f` を含まないものとする。

```python
def test_every_psql_command_sets_verified_tls_inline(self): ...  # 3 件以上、全件に "PGSSLMODE=verify-full " と "PGSSLROOTCERT="
def test_query_commands_are_read_only(self): ...                 # -f なしの全件に "default_transaction_read_only=on"
def test_write_commands_are_not_read_only(self): ...             # -f ありの全件に "ON_ERROR_STOP=1" があり、read_only がない
def test_database_item_is_read_by_id(self): ...                  # "op://gnucash/n4k5eoi3jxo7ynmsfxisls7liu/server" を含む
def test_tunnel_access_keeps_host_verification(self): ...        # "export PGHOSTADDR=127.0.0.1" を含む
def test_skill_is_self_contained(self): ...                      # SKILL.md と references/*.md に "](../" と "gnucash-import" がない
def test_frontmatter_names_skill(self): ...                      # 先頭が "---\nname: gnucash\ndescription: "
def test_agent_links_resolve_to_skill(self): ...                 # .claude/skills/gnucash と .kiro/skills/gnucash が symlink で .agents/skills/gnucash に解決
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests.test_gnucash_skill_docs -v`
Expected: FAIL（`SKILL.md` が存在しない）

- [ ] **Step 3: Write `gnucash/SKILL.md`, move the schema, and add the links**

`description` は、GnuCash の帳簿データを照会する（履歴、支出の推移、残高、ある取引の検索）、取引を手で修正・削除する、取り込み以外で GnuCash データベースに触れる、の各意図を拾う。本文には `gnucash-import/SKILL.md` の「Database connection」をそのまま移し、照会には `PGOPTIONS='-c default_transaction_read_only=on'` を付けた heredoc 形式の例を、勘定科目のフルパス解決（`references/schema.md` の再帰 CTE）、期間と勘定科目での取引一覧、説明文の `ILIKE` 検索、`quantity` による残高の各例として置く。書き込みには、設計書「取り込み以外の書き込みの検証」の 5 項目を手順として書き、rollback 試行と本番実行の `psql -f` コマンドは今の `gnucash-import` の形を保つ。安全規則には、データベースから読んだ文字列をデータとして扱う、パスワードを変数と成果物に残さない、`y` と `c` の取引は対象を示して承認を得てから変える、を書く。`schema.md` 内の `{account_name}` を埋め込む例は `:'account_name'` に直す。

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest tests.test_gnucash_skill_docs -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add .agents/skills/gnucash .claude/skills/gnucash .kiro/skills/gnucash tests/skill_docs.py tests/test_gnucash_skill_docs.py
git commit -m "feat: add a gnucash skill for querying and editing the database"
```

（`git mv` したスキーマの削除側もこのコミットに含める。）

### Task 3: `gnucash-import` を `gnucash` に委ねる

**Files:**
- Modify: `.agents/skills/gnucash-import/SKILL.md`
- Modify: `tests/test_skill_docs.py`
- Modify: `AGENTS.md`、`README.md`

**Interfaces:**
- Consumes: Task 2 の節見出しと `tests/skill_docs.py` の `psql_commands`、Task 1 の CLI パス `.agents/skills/gnucash/scripts/rollback_copy.py`。

- [ ] **Step 1: Update the tests to the new layout**

```python
def test_every_psql_command_sets_verified_tls_inline(self): ...  # 下限を 1 件に下げ、全件の TLS 指定を検査
def test_import_uses_repository_gnucash_skill(self): ...         # "](../gnucash/SKILL.md" と ".agents/skills/gnucash/scripts/rollback_copy.py" を含み、"<<'PY'" を含まない
def test_connection_is_not_duplicated(self): ...                 # "rds-global-bundle.pem" のダウンロード URL と "export PGHOSTADDR" を含まない
def test_multiple_sql_files_run_separately_as_validated(self): ...  # 既存のまま
```

`test_database_item_is_read_by_id` と `test_tunnel_access_keeps_host_verification` は Task 2 のテストに移ったので削除する。

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests.test_skill_docs -v`
Expected: FAIL（`test_import_uses_repository_gnucash_skill`、`test_connection_is_not_duplicated`）

- [ ] **Step 3: Rewrite the database sections of `gnucash-import/SKILL.md`**

「Database connection」を、`../gnucash/SKILL.md#database-connection` に従うという指示に置き換える。「SQL validation and execution」は、`validate_sql.py` の実行と `--allow-counterparty-unreconciled`、実行直前の重複検出と GUID 未使用の確認、複数ファイルを一つずつ実行する規則、実行後の確認を残し、rollback コピーの heredoc を `python3 -I .agents/skills/gnucash/scripts/rollback_copy.py "$work_dir/import.sql" "$work_dir/rollback.sql"` に、`psql -f` の詳細を `gnucash` の「Writes」への参照に置き換える。「Existing unverified transactions」の UPDATE/DELETE ファイルも同じ参照にする。重複検出とクレジットカードの照会例は、`gnucash` の照会コマンド（読み取り専用）に合わせる。GUID キャッシュの再生成コマンドは残し、その `psql` に `default_transaction_read_only=on` を付ける。「References」の `gnucash-schema.md` を `../gnucash/references/schema.md` に替え、先頭に「データベース操作は同じリポジトリの `.agents/skills/gnucash/` を使い、全体にインストールされた版を使わない」と書く。

- [ ] **Step 4: Update `AGENTS.md` and `README.md`**

`AGENTS.md` の Conventions に、スキルが `gnucash`（データベース操作）と `gnucash-import`（取り込み）の二つで、それぞれ `.agents/skills/<name>/` だけを編集し、`.claude/skills/` と `.kiro/skills/` はシンボリックリンクであることを書く。`gnucash` はスキルのディレクトリ内で完結させることも書く。Validation の `compileall` と `basedpyright` に `.agents/skills/gnucash/scripts` を加える。`README.md` の使い方に、履歴の照会や修正は `gnucash` スキルが担うことを一文で足す。

- [ ] **Step 5: Run the full validation**

Run: `python3 -m unittest discover -s tests && python3 -m compileall -q scripts .agents/skills/gnucash-import/scripts .agents/skills/gnucash/scripts && basedpyright scripts .agents/skills/gnucash-import/scripts .agents/skills/gnucash/scripts && git add -A && uvx --with pre-commit-uv==4.3.0 pre-commit@4.6.2 run --all-files && git diff --check`
Expected: すべて成功、basedpyright のエラー 0

- [ ] **Step 6: Commit**

```bash
git add .agents/skills/gnucash-import/SKILL.md tests/test_skill_docs.py AGENTS.md README.md
git commit -m "refactor: delegate GnuCash database steps to the gnucash skill"
```

### Task 4: マージと配布

**Files:**
- Move: `docs/superpowers/specs/2026-12-12-gnucash-skill-design.md` → `docs/superpowers/archive/specs/`、`docs/superpowers/plans/2026-12-12-gnucash-skill.md` → `docs/superpowers/archive/plans/`
- Modify (dotfiles): `run_install-skills.sh`

- [ ] **Step 1: Archive the spec and plan on the branch**

`git mv` で移し、`docs: archive the gnucash skill spec and plan` でコミットする。

- [ ] **Step 2: Push and open the pull request**

利用者の確認を得てから push し、タイトル `feat: add a gnucash skill for database queries and edits` で PR を作る。Pullfrog がマージしなければ利用者にマージを頼む。

- [ ] **Step 3: Add the installer line in dotfiles**

マージ後、`~/.local/share/chezmoi/run_install-skills.sh` の `install_skills oracle/skills db` の次（所有者名の順）に、コメント 1 行と `install_skills rewse/gnucash-import-agent gnucash` を足す。dotfiles の main 上で `uvx pre-commit run --all-files` と `uv run python -m unittest discover -s tests` を通し、`feat: install the gnucash skill from gnucash-import-agent` でコミットする。

- [ ] **Step 4: Apply and verify**

利用者の確認を得て push した後、`chezmoi --no-pager apply` を実行する。
Expected: `~/.agents/skills/gnucash/SKILL.md` と `~/.agents/skills/gnucash/scripts/rollback_copy.py` が存在し、Kiro と Claude のスキル一覧に `gnucash` が出る。
