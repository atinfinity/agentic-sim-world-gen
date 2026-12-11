# クラウドで使う（画面の無いGPUインスタンス）

Isaac Sim・Claude Code・agentic-sim-world-genは、クラウドのGPUインスタンスで動かす。手元のPCでは、sshのターミナルでClaudeに頼み、ブラウザでプレビューを見るだけ。
インスタンスに画面（X / Wayland）は要らない。Isaac SimはheadlessでGPU描画する。
形は[ssh先で使う](use-ssh.md)と同じで、違うのはインスタンスの用意・外に開くポート・止め忘れの3つ。GPU機の前で使うなら[全部手元で使う](use-local.md)。

```mermaid
flowchart LR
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
| ⑥ | agentic-sim-world-gen-mcp（通信なし） | アセットの検索。SimReady Central・Isaac同梱アセット・Poly Havenのモデル・CC0のPBR素材（ambientCG・Poly Haven）は、リポジトリ同梱の索引で探すので通信しない（Poly HavenのモデルとPBR素材は、使うときだけHTTPSで取得する） |
| ⑦ | agentic-sim-world-gen-mcp → Isaac Sim | `ISAACSIM_PYTHON`（か`ISAACSIM_PATH`のpython.sh）でスクリプトを起動し、結果をシーンのフォルダに書かせる。ライブモードの接続先127.0.0.1:8226は、画面の無いインスタンスでは使わない |
| ⑧ | Isaac Sim → Hugging Face / S3 | シーンが参照するアセットのUSD・テクスチャ（初回はダウンロードに時間がかかる） |

インスタンスに入ってくる通信はssh（:22）だけでよい（セキュリティグループ・ファイアウォールで22だけ開ける。8765は開けない）。ほかはインスタンスから外へのHTTPS。

入力の写真・図面もインスタンスに置く（「3. 使う」の`scp`）。写真から部屋を作るとき、Claudeは写真を切り出して画素の位置を読むので、写真はClaudeと同じ機械に無いといけない。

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
2. Isaac Sim 6.1（pip版かスタンドアロン版）とagentic-sim-world-genを入れる（[全部手元で使う「2. インストール」](use-local.md#2-インストール)の1・2と同じ）。
3. Claude Codeとtmuxを入れ、Claude Codeにログインする。
4. 環境変数を`~/.profile`か、`~/.bashrc`の**冒頭**（`case $- in`で対話シェル以外を抜ける行より前）に書く。
   末尾に書くと、`ssh <インスタンス> 'コマンド'`のような対話でないシェルには効かない。

   ```bash
   export ISAACSIM_PYTHON=~/isaacsim_venv/bin/python   # pip 版の venv の python。スタンドアロン版を ~/isaacsim 以外に置いたなら ISAACSIM_PATH=<その場所>
   export OMNI_KIT_ACCEPT_EULA=YES                       # 非対話で Isaac Sim を動かすのに必要
   ```

5. 作業フォルダを作る（リポジトリの外に）：`cd agentic-sim-world-gen && .venv/bin/agentic-sim-world-gen workspace ~/agentic-sim-world-gen-ws`
6. 確かめる：リポジトリで次のコマンドを流し、`out/study/check.png`ができれば、headlessの描画が動いている。

   ```bash
   source .venv/bin/activate
   agentic-sim-world-gen resolve examples/p0_study_room.json -o out/study
   agentic-sim-world-gen compose out/study/scene.resolved.json
   agentic-sim-world-gen check out/study
   ```

   初回はアセットのダウンロードとシェーダーのコンパイルで数分かかる。

## 3. 使う

手元のPCから、プレビュー用のポートを転送して入る：

```bash
ssh -L 8765:127.0.0.1:8765 <インスタンス>
tmux new -s agentic-sim-world-gen          # 回線が切れても Claude の作業が止まらないように
cd ~/agentic-sim-world-gen-ws && claude
```

初回に`.mcp.json`の`agentic-sim-world-gen` MCPサーバーを承認し、あとは日本語で頼む（「6畳の書斎を作って。机と椅子、壁際に本棚」）。
checkはheadlessで1回40〜50秒（初回はアセットの取得で数分）。結果はプレビューの「Isaac Simチェック」で回して見る。

### プレビュー

- 頼まなくても開く。Claudeはシーンを作った直後（候補を出すとき）に`open_preview`を呼び、インスタンスの
  `127.0.0.1:8765`でプレビューのHTTPサーバーを起動する（外部には公開しない）。
- 画面が無いのでブラウザは開けない。代わりにClaudeの返答にURL（例`http://127.0.0.1:8765/<シーン名>/preview.html`）と
  `ssh -L`の手順が出るので、そのURLを手元のブラウザで開く。
- ページは1秒ごとに更新を確かめ、ツールが呼ばれるたびに変わった部分だけを書き換える（ページを読み直さないので、開いた行や
  スクロール位置はそのまま）。表示されるもの：
  - 進み具合
  - 配置の問題（日本語）
  - 上から見た配置図（写真のカメラ 📷 も）。物はドラッグで動かせる
  - Isaac Simチェック：物理のあと部屋を周りから撮った画像。ドラッグか ← → で回せる
  - 変更履歴：「取り消す」で1つ前の版に、行の「ここに戻す」でその版に戻せる
  - アセット候補：1物体1行で、作業中の物だけ開く。「要確認のみ」で代用・ライセンス要確認・非商用・配置の問題のある物に絞れる
  - ライセンスと入手先：ライセンス別の表、入手先と版（アセットごとの版、未コミットの変更の警告）

  ![プレビュー（上から順に、進み具合・配置の問題・配置図とIsaac Simチェック・変更履歴・アセット候補）](images/gs_preview.jpg)

- プレビューのサーバーはClaude Codeのセッションの中で動く。`claude`を終えると止まるので、起動し直したあとに
  もう一度見るときはClaudeに「プレビューを開いて」と頼む（作業中に頼む必要はない）。
- sshが切れるとプレビューも見えなくなる。tmuxの中のClaudeは動き続けるので、`ssh -L …`でつなぎ直して`tmux attach -t agentic-sim-world-gen`。

### 入力を渡す・結果を持ってくる

```bash
# 写真や図面をインスタンスへ
scp -r ~/photos/living <インスタンス>:~/agentic_sim_world_gen_inputs/living
# できたシーンを手元へ（scene.resolved.json と textures/ を含むフォルダごと）
rsync -av <インスタンス>:~/agentic-sim-world-gen-ws/scenes/study ./
# 手元で scene.usda を作り直す（手元にも agentic-sim-world-gen を入れておく）
agentic-sim-world-gen compose ./study/scene.resolved.json
```

インスタンスで作った`scene.usda`は、色や画面の画像を変えた物や`--localize`した物があると、そのままでは手元で開けない。それらはインスタンスのHugging Faceキャッシュをインスタンス上の絶対パスで参照しているため（`--localize`はそのマシンのキャッシュに落とすだけで、USDの横にはコピーしない）。部屋のテクスチャ（`textures/`）は`scene.usda`からの相対パスなので、フォルダごと持ってくれば切れない。手元で`agentic-sim-world-gen compose`をやり直せば、キャッシュのパスが手元のものに変わる。
手元でのcomposeは、アセットをURLで参照する分（色や画面の画像を変えない物）はネット越しに開け、色や画面の画像を変えた物は手元のキャッシュに取得する（`huggingface_hub`が要る）。

## 4. できないこと・注意・トラブルシューティング

| 症状 | 対処 |
|---|---|
| プレビューのURLのポートが8765でない | 8765が使用中（別のセッション・別の作業フォルダ）だと、このフォルダが前回使った番号（`~/.cache/agentic-sim-world-gen/preview_ports.json`）か、次の空き番号で起動する。返された番号で`ssh -L`し直すか、`agentic-sim-world-gen workspace … --env AGENTIC_SIM_WORLD_GEN_PREVIEW=127.0.0.1:8766`のようにフォルダごとの番号を決めておく |
| 使い終わったのに課金が続く | GPUインスタンスは止めるまで課金される。tmuxのClaudeを終えてからインスタンスを停止する（ディスクを残せば、次はインストール無しで再開できる） |
| 「ライブモード」を頼んでもheadlessで動く | 画面の無いインスタンスでは想定どおり。結果は同じで、毎回Isaac Simを起動する分だけ遅い（1回40〜50秒） |
| `Isaac Sim not found` / 止まったまま | `ISAACSIM_PYTHON`（か`ISAACSIM_PATH`）と`OMNI_KIT_ACCEPT_EULA=YES`が、`claude`を起動したシェルに入っているか |
| スクショが真っ黒 | GPUとドライバーがRTX描画に対応しているか。`nvidia-smi`でGPUが見えるか |

Isaac Simの3D画面を手元で見たい場合は、インスタンスでIsaac Simをストリーミング用に起動し、
手元のWebRTCクライアントでつなぐ方法がある（試していない）。

claude.ai/codeのクラウドセッション（Anthropic側のサンドボックス）にはGPUが無いので、
そこでは検索・配置・USD出力までしかできない。
