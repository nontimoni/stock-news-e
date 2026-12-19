# stock-news-e

ニュースの受信時刻と米国株の1分足を照合し、短期売買の仮説を進化させる研究用プログラム。**仮想検証専用**です。注文機能はありません。見出しの収集、重複の整理、銘柄との照合、評価に生成AIのAPIは使いません。

## 最初の実験で分かったこと

FOMCの定例声明後、米国株ETFのSPYに短期の反発があるかを調べました。2021〜2024年の32回でルールを選び、選択後に2025年1〜9月の6回を別に評価しました。各試算の元手は10万円、月の購入上限も10万円、1回1株です。

| 期間・条件 | 購入 | 最終額 |
|---|---:|---:|
| 開発32回・標準費用 | 12回 | 96,448円 |
| 後続6回・標準費用 | 4回 | 98,092円 |
| 後続6回・費用2倍 | 4回 | 96,190円 |
| 後続6回・売買片道0.01%、為替費用なし | 4回 | 99,927円 |
| 後続6回・費用なし | 4回 | 100,003円 |
| 後続6回・現金保有 | 0回 | 100,000円 |

選んだルールは、利下げを除く発表の8分後、直前より価格が下がり、8分間の平均出来高が直前1分以上なら9分後の始値で買うものです。保有は原則5分。分足終値が買値から0.15%以上下がれば、処理に1分を見込んで早めに売ります。

標準の想定費用は片道ごとに売買額の0.10%を円単位で切り上げ、為替は1ドルあたり0.25円を加算しました。後続期間では4取引とも損失となり、**採用を見送りました**。金利条件を外しても同じ4回の取引となり、ニュースの内容による改善も確認できませんでした。

この実験では発表の5分後に情報を受信すると仮定しました。配信の実測遅延、売買気配、当日の為替変動、税は反映していません。対象は単一ETFであり、個別株の突発ニュースを使った成績は未評価です。

## テストと動作確認

Python 3.12とNode.js 24で確認。Pythonの標準ライブラリと米東部時間のタイムゾーンデータを使います。収集用の外部接続やGoogleの権限はテストに不要です。

```sh
python3 -m unittest discover -q
node tools/news_gas/test.cjs
```

合成データで10世代を試すには、リポジトリのルートから次を実行します。上表は実データに基づく別の検証です。原データと収集履歴は同梱しません。

```sh
python3 - <<'PY'
from tests.test_news_evolution import panels
from research.news_trial import freeze
result = freeze(panels(), 10)
print(result["id"], result["gene"])
print(result["state"]["generations"][-1])
PY
```

## 探索方法

各世代24案です。過去の候補から売買の組み合わせが異なる上位10案までを親にします。微調整や無作為生成で好成績だった案も交配に参加できます。12取引かつ3年分以上で、取引あたりの平均純損益率から年別平均の標準偏差の4分の1を差し引いて採点します。

第2世代以降は、微調整・無作為生成・構造変更・交配に各3枠を確保します。新しい売買を生み、前回の親の有効な点数の中央値を超えた割合に応じて、次の12枠を配分します。最初の実験では10世代で初期4案、微調整69案、無作為58案、構造変更50案、交配59案となりました。別に240案の無作為探索も実行しました。詳細は [news_search.py](stocklab/news_search.py) と [news_evolution.py](stocklab/news_evolution.py) にあります。

## FOMC検証を再現する

入力は各配信元の利用条件に沿って用意します。ローカルの private/ 以下に置き、生成したデータも公開しないでください。

- [FOMCの声明](https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm)を参照し、labels.csv を列名 `date,upper_bp,delta_bp,dissent,source` で作成。日付、目標レンジ上限と変更幅（bp）、反対票数、出典を記録します。
- [H.10のドル円](https://www.federalreserve.gov/releases/h10/hist/dat00_ja.htm)から fx.csv を列名 `date,obs_date,jpy_per_usd,source` で作成。声明当日とその7日前の各日について、各日の前週金曜の観測日と公表済みの値を入力します。日付は YYYY-MM-DD です。
- [SPY分足の参照版](https://github.com/prsdro/spy/tree/36c18e584a32cd3b4f119a15ef786e3a023fdcb7/spy_contents/spy)に対応する月別ファイル prices/YYYY-MM.csv を用意。ヘッダーなしで米東部時間の分開始日時（YYYY-MM-DD HH:MM:SS）、始値、高値、安値、終値、出来高の順です。各日の13時59分から14時29分までが必要です。

開発期間で条件を固定した後に後続期間を採点します。出力は既存ファイルを上書きしません。

```sh
python3 -m research.news_panel --prices private/prices --labels private/labels.csv --fx private/fx.csv --since 2021-01-01 --through 2024-12-31 --out private/development.json
python3 -m research.news_trial fit private/development.json --generations 10 --out private/frozen.json
python3 -m research.news_panel --prices private/prices --labels private/labels.csv --fx private/fx.csv --since 2025-01-01 --through 2025-09-30 --out private/later.json
python3 -m research.news_trial audit private/later.json --frozen private/frozen.json --out private/audit_once.json
```

世代を継続する場合、入力の出典を記した private/sources.md も用意します。以下の例は手動で1世代だけ進めます。実行時刻は利用環境のスケジューラーで設定できます。採点済みの後続期間は条件の選択に再利用しません。

```sh
(cd private && python3 -m zipfile -c g10.zip development.json frozen.json audit_once.json sources.md)
python3 -m research.news_night private/g10.zip --next 11 --out private/g11.zip
python3 -m research.news_night private/g11.zip
```

## 5分間隔のニュース収集

1. 本人だけが使う新しいGoogle Apps Scriptプロジェクトに [Code.gs](tools/news_gas/Code.gs) をコピーします。プロジェクトの設定でマニフェストをエディタに表示し、[appsscript.json](tools/news_gas/appsscript.json) の内容を反映します。高度なDriveサービスv3と必要な権限を指定する設定です。
2. `installStockNews` を実行し、Googleの権限を確認します。`drive.file` はアプリ単位で許可されたファイルにアクセスする権限です。このコードでは自分で作成した専用フォルダとファイルだけを扱います。`script.external_request` は公開RSSの取得とGoogle Drive APIへの接続、`script.scriptapp` は不在時の自動実行に使います。メールアドレスの読み取りやメール送信の権限は不要です。
3. 初回実行時に、Drive内に `stock_news_e_private` を新しく作り、IDをユーザープロパティに保存します。同名の既存フォルダは選びません。フォルダとファイルは本人所有・非共有で、このアプリの識別情報があることを確認します。
4. 初回に少なくとも1つの配信元から取得できると、5分間隔で `pollStockNews` を実行するトリガーを登録します。ウェブアプリの公開は不要です。`stock_e_health_YYYY-MM-DD.jsonl` で配信元ごとの成否を確認し、失敗や記録の途切れは欠測として扱います。`stopStockNews` は収集トリガーだけを解除し、履歴を残します。

[FRBの金融政策RSS](https://www.federalreserve.gov/feeds/feeds.htm) と [GDELTの記事一覧](https://blog.gdeltproject.org/announcing-the-gdelt-article-list-rss-feed/) を使います。GDELTでは日英の指定語を含む見出しと直近の訂正を記録します。重複判定はGDELTではUTC当日と前日が対象です。全件取得や時刻の正確さは保証できません。ファイルの上限は4MiBです。[Googleの実行枠](https://developers.google.com/apps-script/guides/services/quotas)や配信元の状況も確認してください。

## 収集後の照合

Driveから取得したJSONLを private/feeds/ に置きます。過去の訂正元のファイルも含めてください。初期設定は米金融政策とSPYの照合です。次の例で直近24時間の件数と取得状態を表示し、指定時点までのイベントを保存します。

```sh
python3 -m research.news_digest private/feeds --as-of "$(date -u +%FT%TZ)" --events private/events.jsonl
python3 -m stocklab.news_replay private/events.jsonl --as-of "$(date -u +%FT%TZ)" --alerts-only
```

`health` 内の `rss_lag` には、直近24時間でのRSS記載時刻から初回取得までの秒数の中央値と、600秒を超えた件数を配信元別に記録します。読み込んだ成功ログの先頭回は過去の見出しを含むため除き、訂正、日時不明、未来時刻、対応ログなしも除外理由別に数えます。件数ゼロなら中央値は未評価です。RSS記載時刻と記事の実際の初出時刻には差があり得ます。

配信取得とDriveのファイル本文の読み込みには、各リクエストで6秒の待ち時間を指定しています。解析やDriveでの書き込みは別途時間がかかります。日付がUTCで同じで、GDELTのRSSが前回正常に保存した内容と同一なら、再解析を省きます。取得エラーと空のRSSは欠測として記録します。

別の銘柄を追加する際は `--links private/links.json` を news_digest に指定します。次は架空の仕入れ先を含む例です。関係が判明した時刻を known_at に指定し、将来の情報が過去に混入するのを防ぎます。

```json
{"links":[{"symbol":"TEST","relation":"supplier","aliases":["ACME"],"known_at":"2021-01-01T00:00:00Z"}],"source_domains":{"example.org":"sample"},"official_sources":[]}
```

[news_replay.py](stocklab/news_replay.py) は受信時刻、訂正、撤回、発信元に応じ、仮想の購入、見送り、取消、保有、売却を再生します。[news_topics.py](research/news_topics.py) は一般ニュースと米国株の組み合わせを独立して評価します。日付の重ならない開発・評価期間を設定し、[テスト用の入力例](tests/test_news_topics.py) を参考に、事前に決めた26分間の分足と当時利用できた為替を用意してください。短縮取引、売買停止、欠損は事前に確認が必要です。収録した取引日カレンダーの範囲は2000〜2026年です。
