# クラウドで使う（画面の無いGPUインスタンス）

Isaac Sim・Claude Code・agentic-sim-world-genは、クラウドのGPUインスタンスで動かす。手元のPCでは、sshのターミナルでClaudeに頼み、ブラウザでプレビューを見るだけ。
インスタンスに画面（X / Wayland）は要らない。Isaac SimはheadlessでGPU描画する。
形は[ssh先で使う](use-ssh.md)と同じで、違うのはインスタンスの用意・外に開くポート・止め忘れの3つ。GPU機の前で使うなら[全部手元で使う](use-local.md)。

```mermaid
flowchart TD
  subgraph local["手元のPC"]
    term["ターミナル<br/>（sshクライアント）"]
    browser["ブラウザ"]
  end
  subgraph cloud["クラウドのインスタンス（Ubuntu＋RTX GPU、画面なし）"]
    sshd["sshd :22"]
    subgraph tmux["tmux"]
      claude["claude<br/>（Claude Code）"]
    end
    subgraph mcp["agentic-sim-world-gen-mcp（claudeの子プロセス）"]
      svc["検索・配置・USD出力・<br/>ライセンス"]
      preview["プレビューのHTTPサーバー<br/>127.0.0.1:8765"]
    end
    isaac["Isaac Sim（headless）<br/>check・写真比較のたびに起動して終了"]
    files[("シーンのフォルダ<br/>~/agentic-sim-world-gen-ws/scenes/&lt;名前&gt;")]
  end
  subgraph net["インターネット"]
    anthropic["Anthropic API"]
    hf["SimReady Central<br/>（USD・サムネイル）"]
    s3["Isaac Simアセット<br/>（公開S3）"]
  end
  term -- "① ssh :22" --> sshd
  sshd -- "端末" --> claude
  browser -- "② http://127.0.0.1:8765<br/>（ssh -Lでsshd経由）" --> preview
  browser -- "③ サムネイル（HTTPS）" --> hf
  claude -- "④ HTTPS" --> anthropic
  claude -- "⑤ MCP（stdio）" --> svc
  svc -- "⑦ 子プロセス" --> isaac
  isaac -- "⑧ USD・テクスチャ（HTTPS）" --> hf
  isaac -- "⑧" --> s3
  svc -- "書く" --> files
  isaac -- "check.pngなど" --> files
  preview -- "読む" --> files
  claude -. "写真・画像を直接読む" .-> files
```

| # | どこからどこへ | 中身 |
|---|---|---|
| ① | 手元のターミナル → インスタンスのsshd | 操作。tmuxの中のclaudeに日本語で頼む |
| ② | 手元のブラウザ → プレビューのHTTPサーバー | preview.html・preview.json（1秒ごと）・配置図・スクショ。`ssh -L 8765:127.0.0.1:8765`でsshの中を通る。外部には公開しない |
| ③ | 手元のブラウザ → Hugging Face / S3 | 候補のサムネイル（URLのものはブラウザが直接取る。`local:`のものはシーンの`.preview/`にコピーして ② で配る） |
| ④ | claude → Anthropic API | Claudeとの対話（Claude Codeのログインが要る） |
| ⑤ | claude ↔ agentic-sim-world-gen-mcp | MCP。作業フォルダの`.mcp.json`に従いclaudeがリポジトリの`.venv/bin/agentic-sim-world-gen-mcp`を起動し、標準入出力でやり取りする。スクショやサムネイルもここで画像としてClaudeに渡る |
| ⑥ | agentic-sim-world-gen-mcp（通信なし） | アセットの検索。SimReady Central・Isaac同梱アセット・Poly Havenのモデル・ArchVisアセット・CC0のPBR素材（ambientCG・Poly Haven）は、リポジトリ同梱の索引で探すので通信しない（Poly HavenのモデルとPBR素材は、使うときだけHTTPSで取得する） |
| ⑦ | agentic-sim-world-gen-mcp → Isaac Sim | `ISAACSIM_PYTHON`（か`ISAACSIM_PATH`のpython.sh）でスクリプトを起動し、結果をシーンのフォルダに書かせる。ライブモードの接続先127.0.0.1:8226は、画面の無いインスタンスでは使わない |
| ⑧ | Isaac Sim → Hugging Face / S3 | シーンが参照するアセットのUSD・テクスチャ（初回はダウンロードに時間がかかる） |

インスタンスに入ってくる通信はssh（:22）だけでよい（セキュリティグループ・ファイアウォールで22だけ開ける。8765は開けない）。ほかはインスタンスから外へのHTTPS。

入力の写真・図面もインスタンスに置く（[ssh先で使う「4. 入力を渡す・結果を持ってくる」](use-ssh.md#4-入力を渡す結果を持ってくる)）。

## 1. 画面が無くてもできること

| 機能 | 画面の無いインスタンスで |
|---|---|
| 検索・配置・USD出力・ライセンス | できる |
| `check_in_isaac`（物理チェック＋スクショ） | できる（headless） |
| `compare_photo`・`view_fronts`・`generate_data` | できる（headlessで描画） |
| 候補・配置図・進み具合のプレビュー | 手元のブラウザで見る（下の「3. 使う」の「プレビュー」） |
| ライブモード（`live=true`） | できない。headlessに切り替えて続ける（報告の`live_fallback`） |

Claudeはスクショ・比較画像・候補のサムネイルをMCPの画像として受け取るので、画面が無くても見て判断できる。

## 2. インスタンスの準備

1. Ubuntu＋RTX世代のGPU（Isaac Sim 6.1の動作要件を満たすもの）とNVIDIAドライバーを用意する。
2. Claude Codeとtmuxを入れ、Claude Codeにログインする。
3. Isaac Sim・agentic-sim-world-genのインストール、環境変数（`~/.profile`か`~/.bashrc`の冒頭）、作業フォルダ`~/agentic-sim-world-gen-ws`は[ssh先で使う「2. GPU機の準備」](use-ssh.md#2-gpu機の準備)と同じ（GPU機をインスタンスに読み替える）。
4. 確かめる：リポジトリで次のコマンドを流し、`out/study/check.png`ができれば、headlessの描画が動いている。

   ```bash
   source .venv/bin/activate
   agentic-sim-world-gen resolve examples/study_room.json -o out/study
   agentic-sim-world-gen compose out/study/scene.resolved.json
   agentic-sim-world-gen check out/study
   ```

   resolveは進み具合を[1/3]〜[3/3]で表示する（所要時間の目安は[Getting Started「5. CLIで同じことをする」](getting-started.md#5-cliで同じことをする)）。
   初回はアセットのダウンロードとシェーダーのコンパイルで数分かかる。

## 3. 使う

手元のPCからプレビュー用のポートを転送して入り、tmuxの中でClaude Codeを起動する手順は[ssh先で使う「3. 最初のワールド」](use-ssh.md#3-最初のワールド)の1・2と同じ（`<gpu-host>`を`<インスタンス>`に読み替える）。
checkはheadlessで1回約32秒（[条件](getting-started.md#5-cliで同じことをする)。初回はアセットの取得で数分）。結果はプレビューの「Isaac Simチェック」で回して見る。

### プレビュー

- 頼まなくても開く。Claudeはシーンを作った直後（候補を出すとき）に`open_preview`を呼び、インスタンスの
  `127.0.0.1:8765`でプレビューのHTTPサーバーを起動する（外部には公開しない）。
- 画面が無いのでブラウザは開けない。代わりにClaudeの返答にURL（例`http://127.0.0.1:8765/<シーン名>/preview.html`）と
  `ssh -L`の手順が出るので、そのURLを手元のブラウザで開く。
- ページは1秒ごとに更新を確かめ、ツールが呼ばれるたびに変わった部分だけを書き換える（ページを読み直さないので、開いた行やスクロール位置はそのまま）。表示されるもの：
  - 進み具合
  - 配置の問題（日本語）
  - 上から見た配置図（写真のカメラ 📷 も）。物はドラッグで動かせる
  - Isaac Simチェック：物理のあと部屋を周りから撮った画像。ドラッグか ← → で回せる
  - 変更履歴（「取り消す」「ここに戻す」の使い方は[Getting Started「プレビューで見るもの」](getting-started.md#プレビューで見るもの)）
  - アセット候補：1物体1行で、作業中の物だけ開く。「要確認のみ」で代用・ライセンス要確認・非商用・配置の問題のある物に絞れる
  - ライセンスと入手先：ライセンス別の表、入手先と版（アセットごとの版、未コミットの変更の警告）

  ![プレビュー（上から順に、進み具合・配置の問題・配置図とIsaac Simチェック・変更履歴・アセット候補）](images/gs_preview.jpg)

- ポートが8765でないとき、sshが切れたとき、`claude`を終えたときは[ssh先で使う「5. できないこと・注意」](use-ssh.md#5-できないこと注意)と同じ。

### 入力を渡す・結果を持ってくる

[ssh先で使う「4. 入力を渡す・結果を持ってくる」](use-ssh.md#4-入力を渡す結果を持ってくる)と同じ（`<gpu-host>`を`<インスタンス>`に読み替える）。

## 4. 課金・トラブルシューティング

| 症状 | 対処 |
|---|---|
| 使い終わったのに課金が続く | GPUインスタンスは止めるまで課金される。tmuxのClaudeを終えてからインスタンスを停止する（ディスクを残せば、次はインストール無しで再開できる） |

ライブモードは[ssh先で使う「5. できないこと・注意」](use-ssh.md#5-できないこと注意)、`Isaac Sim not found`、スクショが真っ黒などは[「6. トラブルシューティング」](use-ssh.md#6-トラブルシューティング)と同じ。

Isaac Simの3D画面を手元で見たい場合は、インスタンスでIsaac Simをストリーミング用に起動し、
手元のWebRTCクライアントでつなぐ方法がある（試していない）。

claude.ai/codeのクラウドセッション（Anthropic側のサンドボックス）にはGPUが無いので、
そこでは検索・配置・USD出力までしかできない。
