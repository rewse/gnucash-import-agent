# GnuCash データベース操作スキル 設計

## 目的

`gnucash-import` スキルには、明細の取り込み手順と、GnuCash の PostgreSQL データベースへの接続、照会、書き込みの手順が一緒に書かれている。そのため、明細を取り込まずに過去の履歴を調べたいとき（ある費目の推移、ある店でいつ買ったか、口座残高の確認など）や、取り込み以外の理由で取引を直したいときに、取り込み用のスキルを読み込むしかない。

データベースの読み書きを新しい `gnucash` スキルに切り出し、どのディレクトリからでも使えるようにする。`gnucash-import` はデータベースを扱う場面で `gnucash` スキルを使い、明細の取り込みに固有の手順だけを持つ。

## ゴール

- `gnucash` スキルだけで、接続、照会、書き込み、書き込み後の確認ができる。
- 履歴の照会は読み取り専用トランザクションで実行し、照会のつもりのコマンドがデータを変更しないようにする。
- `gnucash-import` の接続手順と書き込み手順を `gnucash` スキルへの参照に置き換え、同じ手順を二か所に持たない。
- 取り込みの安全性を今より弱めない。取り込みでは、`validate_sql.py` による検証、rollback 試行、実行後の確認を今と同じ順序と条件で行う。
- gnucash-import-agent リポジトリだけで両スキルが揃い、clone した人がそのまま使える。
- 保守者の環境では、chezmoi の `run_install-skills.sh` が `gnucash` スキルを全体スキルとして配る。

## 非ゴール

- 取り込みスクリプト、`validate_sql.py`、アカウント GUID キャッシュの形式と置き場所は変えない。
- 照会結果をグラフや表計算ファイルにする機能は作らない。
- GnuCash アプリケーション本体や XML 形式のファイルは扱わない。

## アンチゴール

- 照会用の手順で、TLS 検証（`sslmode=verify-full`）を省いた接続ができてしまうこと。
- 取り込み以外の書き込みが、今の UPDATE/DELETE 修正ファイルより緩い手順で実行されること。
- `gnucash` スキルが gnucash-import-agent の clone の存在を前提にし、全体スキルとして配ったときに動かないこと。

## 制約

- データベースは Amazon Aurora PostgreSQL で、自宅からは VPN、外出先からは SSH トンネル経由でのみ到達できる。接続情報とパスワードは 1Password から `op read` で読み、パスワードは `psql` を実行するコマンドの中でだけ読む。
- 全体スキルは `skills add` でコピーされ、`~/.agents/skills/gnucash/` などに置かれる。このため、`gnucash` スキルの手順とスクリプトはスキルのディレクトリ内で完結させ、リポジトリの他の場所を参照しない。
- リポジトリは public である。スキルとテストには実際の勘定科目名、金額、個人情報を書かない。

## 検討した方式

| 方式 | 内容 | 長所 | 短所 |
|---|---|---|---|
| A. chezmoi に置く | `gnucash` スキルを dotfiles の `dot_agents/skills/gnucash/` に置き、`gnucash-import` から参照する | 個人環境の設定と一緒に管理できる | public の gnucash-import-agent が外部にない依存先を指すため、単体で動かなくなる |
| B. gnucash-import-agent に置き、chezmoi から配る（採用） | `.agents/skills/gnucash/` を同じリポジトリに追加し、chezmoi は `install_skills` で配る | リポジトリが単体で完結する。取り込み側と同じ CI でテストできる | 配布は chezmoi の apply を経由する |
| C. 複製する | 新しいスキルに接続と照会の手順を複製し、`gnucash-import` はそのままにする | 既存スキルを変えずに済む | 手順が二か所に分かれて食い違う。読み取りと書き込みでスキルが違って分かりにくい |

利用者は、読み取りと書き込みを一つのスキルにまとめる案を選び、置き場所に B を選んだ。

## 設計

### スキルの分担

```mermaid
flowchart LR
  import["gnucash-import<br/>明細取得・レビュー・重複検出・マッピング・SQL 生成"]
  db["gnucash<br/>接続・照会・書き込み・事後確認・スキーマ"]
  pg[("GnuCash PostgreSQL")]
  import -->|データベース操作を委ねる| db
  db --> pg
```

`gnucash` スキルが持つもの:

- 接続: 1Password からの接続情報の読み出し、RDS CA バンドルの用意、`verify-full`、SSH トンネル時の `PGHOSTADDR`、すべての `psql` コマンドで TLS 設定をインラインでも指定すること。
- 照会: `-v` 変数と quoted heredoc で値を渡す書き方、`default_transaction_read_only=on` を付けた照会コマンド、よく使う照会の例（勘定科目のフルパス解決、期間と勘定科目による取引一覧、説明文による検索、残高、通貨とコモディティ）。
- 書き込み: 一つの `BEGIN;` ... `COMMIT;` ブロックに限った SQL ファイル、rollback 試行用のコピーを作るスクリプト、rollback 試行、利用者の承認、実行、実行後の確認。
- 安全規則: データベースから読んだ文字列をデータとして扱うこと、パスワードを変数や成果物に残さないこと、`reconcile_state` が `y` または `c` の取引を変更する前に対象を示して承認を得ること。
- スキーマの説明: 今の `references/gnucash-schema.md` を `gnucash` スキルの `references/schema.md` に移す。

`gnucash-import` に残すもの:

- 取り込みの流れ、ブラウザ操作、明細の扱い、レビュー。
- 取り込みの安全規則と共通マッピング。
- 重複検出、既存の未照合取引の扱い、クレジットカードの規則。
- `validate_sql.py` と、それを rollback 試行の前に通すこと。複数の SQL ファイルを一つずつ実行する規則。
- アカウント GUID キャッシュとその再生成手順、個人設定、ソースの追加手順、固定資産とメール参照の資料。

`gnucash-import` のデータベース関連の節は、`gnucash` スキルの対応する節を読むよう指示し、取り込みに固有の追加条件だけを書く。重複検出の照会例は、接続部分を `gnucash` スキルの照会コマンドに合わせる。

### rollback 試行用スクリプト

今 `SKILL.md` に heredoc で埋め込まれている、`COMMIT;` を `ROLLBACK;` に替えたコピーを作る Python コードを、`gnucash` スキルの `scripts/rollback_copy.py` に移す。判定内容（バックスラッシュ、ブロックコメント、ドル引用、内側のトランザクション制御の拒否）は変えない。単体テストを追加し、heredoc 版と同じ入力を拒否することを確認する。

### 取り込み以外の書き込みの検証

汎用の書き込み検証スクリプトは作らない。取り込み以外の書き込みは、今の `gnucash-import` が UPDATE/DELETE 修正ファイルに課している水準で守る。

- 変更する行を GUID で特定し、変更前の行を照会して利用者に示す。
- UPDATE と DELETE には GUID と、変更前の `reconcile_state` の条件を付ける。
- `rollback_copy.py` の構造検査を通し、rollback 試行で `UPDATE 0` と `DELETE 0` が出ないこと、件数が想定どおりであることを確認する。
- 利用者の承認を得てから実行し、実行後に対象取引の split が釣り合っていることを確認する。
- `accounts`、`commodities`、`prices` への書き込みや DDL は、利用者が明示的に求めたときだけ行う。

### リポジトリ内での参照

`gnucash-import` は、同じリポジトリの `.agents/skills/gnucash/` を相対パスで参照する。rollback 試行用スクリプトもリポジトリ内のパスで呼ぶ。保守者の環境に全体スキルとして配られた `gnucash` が並んでいても、取り込みはブランチの内容と一致するリポジトリ内の版を使う。

### 読み取り専用の照会

照会コマンドには `PGOPTIONS='-c default_transaction_read_only=on'` を付ける。これにより、照会の手順で実行した SQL が INSERT、UPDATE、DELETE を含んでいても、データベースが拒否する。書き込みの手順はこの設定を付けず、rollback 試行を経た SQL ファイルだけを実行する。

### 配置と配布

- リポジトリ: `.agents/skills/gnucash/` を追加し、`.claude/skills/gnucash` と `.kiro/skills/gnucash` をシンボリックリンクにする。
- `AGENTS.md` と `README.md`: スキルが二つになったことと、それぞれの役割を書く。
- テスト: `tests/test_skill_docs.py` の TLS とトンネルの検査を、接続手順を持つ `gnucash` スキルに向ける。`gnucash-import` 側は、残った `psql` コマンドが TLS 設定を持つことを引き続き検査する。
- chezmoi: マージ後、dotfiles の `run_install-skills.sh` に `install_skills rewse/gnucash-import-agent gnucash` を追加する。`rewse/*` はクールダウンの対象外なので、マージ後の apply でそのまま入る。

## 利用者が決めたこと

- 読み取りと書き込みを一つの `gnucash` スキルにまとめ、`gnucash-import` はそれを使う。
- スキルは gnucash-import-agent に置き、chezmoi から配る。
- 照会の読み取り専用は、うっかりの書き込みを防ぐ `default_transaction_read_only=on` で足りるとし、読み取り専用の DB ロールは作らない。SQL 内の `SET default_transaction_read_only = off` や `BEGIN READ WRITE` はこの設定を外せるが、照会の SQL はエージェントが組み立てるため許容する。

## 設計者の判断（利用者の確認待ち）

- スキル名を `gnucash` にする。
- アカウント GUID キャッシュは取り込みスクリプトが使うため `gnucash-import` に残す。`gnucash` スキルは照会ごとに再帰 CTE で勘定科目のパスを解決する。
- `validate_sql.py` は INSERT だけを許す取り込み専用の検証なので `gnucash-import` に残す。
- 固定資産の資料は記帳規則なので `gnucash-import` に残す。
- 照会の既定を読み取り専用にする。
- 取り込み以外の書き込みには新しい検証スクリプトを作らず、今の修正ファイルと同じ水準の手順で守る。
- `gnucash-import` はリポジトリ内の `gnucash` スキルを相対パスで参照する。

## 実装者に任せること

- `gnucash` スキルの節構成と照会例の具体的な SQL。
- `description` の文言。照会、修正、残高確認、履歴調査など、取り込み以外の意図を広く拾えるようにする。
- テストの分割方法。
