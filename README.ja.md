# agentic-sim-world-gen

[![CI](https://github.com/atinfinity/agentic-sim-world-gen/actions/workflows/ci.yml/badge.svg)](https://github.com/atinfinity/agentic-sim-world-gen/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/atinfinity/agentic-sim-world-gen)](LICENSE)
[![Release](https://img.shields.io/github/v/release/atinfinity/agentic-sim-world-gen)](https://github.com/atinfinity/agentic-sim-world-gen/releases)
[![Docs](https://img.shields.io/badge/docs-project%20page-blue)](https://atinfinity.github.io/agentic-sim-world-gen/)

[English](README.md) | 日本語 | [プロジェクトページ](https://atinfinity.github.io/agentic-sim-world-gen/ja/)

日本語（英語も可）の指示・間取り図・写真から、エージェント（Claude Code）がアセットを選んで配置し、Isaac Sim用のワールド（USD）を生成するツール。
アセットは[SimReady Central](https://huggingface.co/spaces/nvidia/simready-central)・Isaac Sim同梱アセット・[Poly Haven](https://polyhaven.com/models)のCC0モデル・NVIDIA OmniverseのArchVisアセット・手持ちのUSDフォルダから選ぶ。

## デモ

[![倉庫を作る様子：Claude Codeとプレビュー、Isaac Simのチェック](docs/images/warehouse_demo.gif)](https://atinfinity.github.io/agentic-sim-world-gen/ja/#デモ)

動作の様子（1ターンの会話、待ち時間は早送り）：作業フォルダのClaude Codeに「24m×16mの倉庫を作って。パレットラックを通路を挟んで4列に並べて、ラックの棚には段ボール箱を載せて。
手前の荷さばき場にパレットとフォークリフト。Isaac Simで物理チェックして、ライセンスもまとめて。」と頼むと、Claudeが既定を決めて一度に検索・配置し、
在庫が載ったラックを候補から空のラックに替えて（`select_asset`）棚に段ボール箱を並べる（`set_fill`）。Isaac Sim 6.1の物理チェックで滑った箱2個と動いたフォークリフトを見つけ、
箱の間隔を広げ、フォークリフトは候補を3つ試して（座席やハンドルの部品がずれる）歩行型の電動スタッカーに替えて合格させる（221物体）。
最後に指示との突き合わせ・ライセンス（すべてCC BY 4.0）を報告し、出来上がりを周り24方向から見る。
アセットは**SimReady Centralだけ**（`AGENTIC_SIM_WORLD_GEN_SOURCES=simready-central`、`AGENTIC_SIM_WORLD_GEN_MDL=0`）、床・壁はこのリポジトリの色とテクスチャ。
Ubuntuの画面の録画（Isaac Simは開かず、checkはheadless。動画の字幕は英語）。GIFは抜粋で、全編の高画質版は[docs/videos/warehouse_demo.mp4](docs/videos/warehouse_demo.mp4)。

![倉庫を作った結果：上から見た画像。パレットラック4列に段ボール箱、荷さばき場にパレットとフォークリフト](docs/images/warehouse_check.jpg)

使ったアセット（すべてCC BY 4.0。詳細は[LICENSES.md](docs/images/warehouse_LICENSES.md)）：
"sm_rack_h3m_s02_01"・"sm_box_cardboard_b02_01"・"sm_vehicle_forklift_orange_a01_01" by NVIDIA（[nvidia/simready-assets](https://huggingface.co/datasets/nvidia/simready-assets)）、
"pallet" by ForgeCAD（[ForgeCAD/simready-assets](https://huggingface.co/datasets/ForgeCAD/simready-assets)）、
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。

**はじめての方は[Getting Started](docs/getting-started.md)**（cloneからIsaac Simでワールドを開くまで）。

## 必要なもの

- Claude Code：サブスクリプション（Pro / Maxなど）、Claude Consoleのアカウント、または対応するクラウド経由で使えること（[Claude Code Quickstart](https://code.claude.com/docs/en/quickstart)）
- Isaac Sim 6.1（Ubuntu 22.04 / 24.04）：[要件](https://docs.isaacsim.omniverse.nvidia.com/6.1.0/installation/requirements.html)と[pipでの導入](https://docs.isaacsim.omniverse.nvidia.com/6.1.0/installation/install_python.html)
- GPU：RTX 2080 Ti（11 GB）で動作確認。Isaac Simを起動したままにするワーカーのGPUメモリは3.8〜7.9 GBだった（[仕組み「Isaac worker」](docs/architecture.md#isaac-worker)）
- Isaac Simが無い・GPUの無い環境でも、検索・プレビュー・USD出力まではできる

> [!IMPORTANT]
> NVIDIAの公式の製品ではなく、NVIDIAの後援・承認も受けていない個人のプロジェクトです。Isaac Sim・Omniverse・SimReady・ReplicatorはNVIDIA Corporationの商標です。

> [!CAUTION]
> アセットのライセンスはアセットごとに違い、非商用（CC-BY-NCなど）の物も選ばれます。シーンごとに書き出す`LICENSES.md`で、使う前に必ず確かめてください。Isaac Sim同梱アセットはNVIDIAのライセンスで、このリポジトリのApache-2.0の対象外です。アセットを同梱したUSDを人に渡すと再配布になります。

> [!CAUTION]
> 写真からシーンを作るときは、人が写っている物を使わないでください。

## 全体図

```mermaid
flowchart TB
  IN["<b>入力</b><br/>文章（日本語・英語）<br/>間取り図：JSON / DXF / IFC / 画像<br/>写真"]
  CC["<b>Claude Code</b><br/>指示を読み、どのツールを呼ぶか決める"]
  subgraph WG["agentic-sim-world-gen（このリポジトリ）：MCPサーバー＋スキル、同じ操作をCLIからも"]
    direction LR
    S["アセットを検索して選ぶ"] --> L["配置<br/>関係・繰り返し・棚への陳列"] --> V["ブラウザで確認<br/>候補の一覧・配置図"] --> U["USDのワールドと<br/>LICENSES.mdを書き出す"]
  end
  SRC["<b>アセットの出どころ</b><br/>SimReady Central<br/>Isaac Sim同梱アセット<br/>Poly Haven CC0<br/>Omniverse ArchVis<br/>手持ちのUSDフォルダ"]
  ISAAC["<b>Isaac Sim 6.1</b><br/>検証のスクリプトを動かす：<br/>物理・スクリーンショット"]
  IN --> CC
  CC -- "ツールを呼ぶ" --> WG
  SRC -- "検索" --> WG
  WG -- "USD" --> ISAAC
  ISAAC -- "結果：手直しして再検証" --> CC
  style WG fill:#536dfe14,stroke:#536dfe,stroke-width:3px
  classDef repo fill:#536dfe2e,stroke:#536dfe
  classDef input fill:#9e9e9e26,stroke:#9e9e9e,stroke-dasharray:5 5
  classDef claude fill:#d977572e,stroke:#d97757,stroke-dasharray:5 5
  classDef assets fill:#e3a0082e,stroke:#e3a008,stroke-dasharray:5 5
  classDef isaac fill:#76b9002e,stroke:#76b900,stroke-dasharray:5 5
  class S,L,V,U repo
  class IN input
  class CC claude
  class SRC assets
  class ISAAC isaac
```

青の太い枠がこのリポジトリ。点線はその外のもの（橙：Claude Code、黄：アセットの出どころ、緑：Isaac Sim、灰：入力）。

## できること

1回の流れ（[Getting Started](docs/getting-started.md#4-claude-codeで最初のワールド)の例。②〜④は実際の画面）：

![指示からワールドまで：日本語で頼む、候補を見て選ぶ、関係で配置・検査、Isaac Simで物理チェック、scene.usdaとLICENSES.md](docs/images/overview_storyboard_ja.jpg)

- **Claude CodeのMCPサーバー＋スキル**（69ツール）。同じ処理をCLI `agentic-sim-world-gen`でも呼べる
- 入力：自然言語（屋内・倉庫・屋外）、間取り図（JSON / DXF / IFC / 画像をなぞる）、写真（出典を記録）
- 配置：関係配置（壁際・机の前・隣・上・向き合う）、繰り返し配置（ラック列＋通路）、棚への物の陳列、重なり・はみ出し・ドア前の検査
- 見た目：床・壁のマテリアル（Isaac Sim同梱のMDL・CC0のPBR）、照明プリセット、雰囲気（moods）、屋外の地面・道路・建物・空（HDRI）
- 確認：候補のサムネイル一覧・配置図（ブラウザのプレビューで動かせる）、Isaac Sim 6.1で物理チェック＋スクショ（headlessか、起動中のIsaac Simでライブ）
- 合成データ：ReplicatorでRGB・bbox・セグメンテーション・深度（COCO / KITTI）
- ロボット向け：ロボット用の2D地図（Nav2のmap.pgm＋map.yaml）とドアから走れる範囲を`nav_map`で出す。同じシーンのGazeboのワールド（world.sdf）も出す。段差や屋外向けに、3Dの点群（.pcd）とOctoMap（.bt）も出せる（`map_3d=true`）（[仕組み「ほかのIsaac Simの処理」](docs/architecture.md#ほかのisaac-simの処理)）
- 人：`actors: true`を指定すると、床全体のナビメッシュと、`seat`を付けた物への`Sit`エフェクター（omni.anim.behavior のキャラクター用）を入れる。指定しなければ何も書かない（[人を歩かせて座らせる](#人を歩かせて座らせる)）
- ライセンス：アセットごとに出典・ライセンスをUSDとLICENSES.mdに記録

物は座標ではなく関係で置く。位置と向きはソルバが計算し、アセットを大きさの違う物に替えても関係は保たれる：

![配置の関係：against_wall・in_front_of・next_to・on・facing・array](docs/images/layout_relations_ja.svg)

該当するアセットが無いときは近い物で代用し、そう報告する。手持ちのアセットのフォルダがあれば`local:`で足せる（下の「手持ちのUSDフォルダ」）。3Dの生成はしない（「[制約と既知の問題](#制約と既知の問題)」）。

## 動作環境

| | 確かめた環境 | 未確認 |
|---|---|---|
| Isaac Sim | 6.1のpip版、Ubuntu 24.04、RTX 2080 Ti | バイナリ（スタンドアロン）版、ほかのバージョン、Windows |
| 本体（検索・プレビュー・USD出力） | Ubuntu 24.04（Python 3.14）、macOS（Apple Silicon、Python 3.12） | Windows |

Isaac Simを使う操作はUbuntuのみ。GPUの無い環境の制約は「[制約と既知の問題](#制約と既知の問題)」。

## クイックスタート

Python 3.12以上と[uv](https://docs.astral.sh/uv/)が要る。

```bash
git clone https://github.com/atinfinity/agentic-sim-world-gen.git
cd agentic-sim-world-gen
uv sync --extra usd --extra hf --extra mcp --extra dev
source .venv/bin/activate
```

安定版を使うときはリリースのタグを指定する（`git clone --branch v0.2.0 ...`か`git checkout v0.2.0`）。`main`は開発中。リリースごとの変更は[CHANGELOG.md](CHANGELOG.md)。

1. Isaac Sim 6.1を入れる（物理チェック・スクショ・合成データを使うときだけ）。pip版は上の`.venv`とは別の専用のvenvに`pip install "isaacsim[all,extscache]==6.1.0.0"`。手順は[docs/use-local.md](docs/use-local.md)
2. Isaac Simの場所を環境変数で伝える。`~/isaacsim`に展開したなら不要で、別の場所なら`ISAACSIM_PATH`、pip版なら`ISAACSIM_PYTHON`（pip版のpython）を指定する。
   非対話で動かすには`OMNI_KIT_ACCEPT_EULA=YES`も要る。ほかの環境変数は[Getting Started「3. 環境変数」](docs/getting-started.md#3-環境変数)
3. 動かす：

```bash
agentic-sim-world-gen resolve examples/study_room.json -o out/study   # 検索 → candidates.html・layout.svg
agentic-sim-world-gen compose out/study/scene.resolved.json              # -> out/study/scene.usda
agentic-sim-world-gen check out/study                                    # Isaac Sim で物理チェック＋スクショ（Ubuntu）
```

usd-coreは`.venv`にだけ入れる（Isaac SimのPythonには入れない）。

## Claude Codeから使う（MCP）

`agentic-sim-world-gen workspace <dir>`で作業フォルダ（リポジトリの外）を作り、そこで`claude`を起動して「6畳の書斎を作って。机と椅子、壁際に本棚」のように頼む（[Getting Started](docs/getting-started.md#4-claude-codeで最初のワールド)）。
`.mcp.json`に`agentic-sim-world-gen`のMCPサーバーが入り、初回に承認する。`.claude/skills/world-gen`がスキル。
リポジトリの中で`claude`を起動しても（リポジトリ直下の`.mcp.json`を使う）動くが、開発用のCLAUDE.mdを毎ターン読むので料金が高く、非推奨。
別ディレクトリから使う場合：`claude mcp add agentic-sim-world-gen -- /path/to/repo/.venv/bin/agentic-sim-world-gen-mcp`

主なツール（全69ツールの引数は[.claude/skills/world-gen/tools.md](.claude/skills/world-gen/tools.md)）：

| ツール | 内容 |
|---|---|
| search_assets | アセット検索：SimReady Central・Isaac同梱・Poly Haven・ArchVis・手持ちフォルダ（英語クエリ＋類義語、サイズ条件、一致スコアで再ランク） |
| plan_questions | 場所ごとに結果を大きく変える質問と、その既定値（まず既定で叩き台を作り、後で聞く） |
| create_scene | SceneSpecから叩き台までを1回で：候補検索・プレビュー、配置に問題が無ければUSD出力と物理なしの描画も |
| show_gallery / start_from_example | 作例と過去のシーンを配置図で並べる / 選んだものから始める（指示があいまいな時） |
| set_purpose | 用途（demo / amr / manipulation / sdg）の既定（密度、ロボットの通路幅など）を当てる |
| open_preview | ブラウザでプレビューを開く（ツールを呼ぶたびに更新。配置図で物を動かす・候補を選ぶ・メモを書ける） |
| get_scene | 状態（候補、選択、配置の問題、プレビューのパス） |
| view_candidates | 候補のサムネイル画像を返す（Claudeが見て選ぶ） |
| select_asset / research_object | 候補の差し替え / クエリを変えて再検索 |
| set_layout | 関係で配置（壁際・机の前・隣・上・向き合う）→ 位置/向きを自動計算 |
| set_array | 繰り返し配置（ラック列＋通路、机の列）。ブロックごとlayoutで配置 |
| set_fill | 棚・冷蔵ケース・ショーケースに商品を並べる（段・幅・列） |
| propose_layouts / choose_layout | 配置の案を2〜4つ出して比べる / 1つ選ぶ |
| set_room | 部屋のサイズ・床/壁（プリセット・色・テクスチャ・MDL）・照明プリセット・天井・ドア/窓（openings）・間取り（plan_file） |
| set_room（屋外） | 屋外の敷地（outdoor・道路/歩道などのareas・建物buildings・空sky） |
| import_floor_plan | 間取り図（JSON / DXF / IFC）を読み込みplan.jsonとplan.svgを出力。IFCの家具は物体の叩き台として返す。画像・PDFはエージェントがなぞってJSONにする |
| set_variants / set_screen | アセットのバリアント選択（照明On/Off、サイネージの`Screen` On/Offなど） / サイネージの画面に任意の画像を映す（出典はLICENSES.mdに記録） |
| move_object / add_object / remove_object | 手動配置、物の追加・削除（まとめて行うadd_objects / move_objectsもある） |
| fill_windows | 空いた窓の開口に窓のアセットとカーテン・ブラインドを入れる |
| moods / apply_mood | 場所に合う雰囲気の一覧 / 床・壁・照明をまとめて当てる |
| select_surface / set_tint | 床・壁のマテリアル候補を選ぶ / 物の色を塗り替える |
| set_assumptions / check_request | 決めたこと（指示か推測か）の記録 / 指示の項目ごとに満たしたかを確かめる |
| compose_scene | scene.usdaを出力 |
| view_fronts | 各物体を想定した正面からIsaac Simで描画（向きの確認、Ubuntuのみ。fillの商品は除く、`ids`で絞れる） |
| check_in_isaac | Isaac Sim（headless）で物理チェック＋スクショ（Ubuntuのみ）。`live=true`で起動中のIsaac Simの画面上で確認、`draft=true`で物理なしの叩き台の描画 |
| finish | 仕上げを1回で：USD出力（古ければ）→ 物理チェック → 指示との突き合わせ → ライセンス。直す物があればそこで止まる |
| set_collider | 当たり判定の無いアセットに見えない箱（または見えている形のまま）の当たり判定を付ける |
| set_input / compare_photo | 入力写真の出典・撮影カメラの記録 / 写真と同じ視点で描画して並べる（Ubuntuのみ） |
| fit_photos | 同じ部屋の写真が複数のとき、写真上の目印から部屋の寸法・開口・各カメラを求める |
| place_from_photos / measure_photo | 写真で位置を求めた物をその位置・向きに置く / 写真と寸法を比べる |
| nav_map | ロボット用の2D地図（Nav2のmap.pgm＋map.yaml）と、ドアから走れる範囲、Gazeboのワールド（world.sdf）。`map_3d=true`で3Dの点群とOctoMapも |
| slam_eval | SLAMで作った地図を正解の地図（シーンをLiDARの高さで切ったもの）と比べて採点する（[ROS 2](docs/use-ros2-maps.md#slam-の地図を作って採点する)） |
| make_building | できあがったシーンを階として積み、エレベーターでつなぐ。ロボットがNav2で乗って別の階へ行ける（[ROS 2](docs/use-ros2-facility.md#エレベーターで別の階へ行く)） |
| make_variants | 完成したシーンのバリエーション（アセット・配置・素材・サイズ）を作る |
| `agentic-sim-world-gen moved-copies`（CLI） | 地図はそのままで家具だけ動かした写しを作る（[古い地図で Nav2 を試す](docs/use-ros2-experiments.md#家具が動いた後に古い地図で-nav2-を評価する)） |
| `agentic-sim-world-gen language-tasks` / `language-score`（CLI） | 「キッチンへ行って」のような指示（英語）を答えつきでシーンから作り、[ロボットを走らせるエージェントを採点する](docs/use-ros2-experiments.md#言葉の指示で走るエージェントを採点する) |
| generate_data | Replicatorで合成データ（RGB・2D bbox・セグメンテーション・深度、COCO/KITTIも）。カメラ・照明・床壁色をランダム化（Ubuntuのみ） |
| license_report | 使用アセットのライセンス集計・帰属表示・警告、LICENSES.md出力 |

シーンは`$AGENTIC_SIM_WORLD_GEN_OUT/<name>/`（既定`~/agentic_sim_world_gen_scenes`）に保存される。

## アセット源

検索元は`AGENTIC_SIM_WORLD_GEN_SOURCES`で選ぶ（既定`simready-central,isaac,polyhaven,archvis`）。

| 名前 | 中身 | 検索のしかた |
|---|---|---|
| `simready-central` | [SimReady Central](https://huggingface.co/spaces/nvidia/simready-central)（Hugging Face） | 同梱の索引`src/agentic_sim_world_gen/data/simready_central.jsonl.gz`をオフラインで検索。USDはHugging Faceに置いたまま、合成するときだけ取得する（※） |
| `isaac` | Isaac Sim同梱アセット | 同梱の索引`src/agentic_sim_world_gen/data/isaac_6.1.jsonl.gz`をオフラインで検索（作り直し：`python scripts/build_isaac_index.py --bbox-props`） |
| `polyhaven` | Poly HavenのCC0 3Dモデル | 同梱の索引をオフラインで検索。シーンを合成するときだけ1kのUSDを取得し、シーンのフォルダにコピーする |
| `archvis` | NVIDIA OmniverseのArchVisアセット（住宅の家具・食器・小物、オフィスの椅子・机、倉庫のラック） | 同梱の索引をオフラインで検索。USDはNVIDIAの公開S3のURLを参照する。物理は入っていないので箱のコライダーを付ける（※2） |
| `usdcraft` | NVIDIAの[USDCraft-10K](https://huggingface.co/datasets/nvidia/USDCraft-10K)（扉・引き出しが動く家電・家具など1万点）と[USDCraft-Daily-10K](https://huggingface.co/datasets/nvidia/USDCraft-Daily-10K)（衣類・寝具・かばん・ケーブルなど日用品1万点。柔らかい物も形は変わらない）。どちらもApache-2.0 | 既定には入らない。`AGENTIC_SIM_WORLD_GEN_SOURCES=+usdcraft`で足す。同梱の索引をオフラインで検索し、シーンを合成するとき（商品を並べる棚など、配置に形が要る物はその前）にその物を取得し、シーンのフォルダにコピーする。USDCraft-10Kの寸法はほとんどがデータセットの説明文の値で、形状を測ったものではないため、大きさは画像で確かめる |
| `artvip` | X-Humanoidの[ArtVIP](https://huggingface.co/datasets/X-Humanoid/ArtVIP)（扉・引き出し・ふた・ボタンが動く家具・家電・工具・医療機器など、540点）。Apache-2.0 | 既定には入らない。`AGENTIC_SIM_WORLD_GEN_SOURCES=+artvip`で足す。同梱の索引をオフラインで検索し、USDはHugging FaceのURL（コミット固定）を参照する（※3） |
| `local:<dir>` | 手持ちのUSDフォルダ | `agentic-sim-world-gen index`で作った索引（下） |

- ※ `simready-central`の索引はNVIDIA公式のSimReadyリポジトリのsubmissionsから作った（Apache-2.0、コミット固定）。非商用のライセンス（CC BY-NC など）のものは入れない。作り直し：`python scripts/build_simready_index.py --submissions <simready-centralのclone>/submissions --bbox --reuse src/agentic_sim_world_gen/data/simready_central.jsonl.gz`（`--reuse`は、コミットが変わっていない行を使い回す）。出所とライセンスは`NOTICE`
- ※2 NVIDIAのダウンロードページには「自分のプロジェクトで自由に使える」とあるが、ファイルの再配布については書かれていない。シーンにアセットごと含めて配る前に確認する。作り直し：`python scripts/build_archvis_index.py`（USDを約8 GB取得する）
- ※3 どれもデータセットの側で世界に固定してあり、小物も持ち上げられない（例外は、ベッドの枕など関節につながっていない付属品）。扉・引き出しは閉じて始まり、引き出しと縦の蝶番の扉は、開けた所で止まる（オーブンのような横の蝶番の扉、ふた、ボタンはばねで戻る）。ROS 2 では`set_entity_state`・[`open_eval`](docs/use-ros2-experiments.md#引き出しや扉を開ける)・[`fetch_eval`](docs/use-ros2-experiments.md#冷蔵庫から物を取り出して運ぶ)で開けられる。`fixed`の物、`fill`で中身を入れた棚（`fixed: false`を付ければ動く）、壁や天井に付けた物では、扉なども動かない。作り直し：`python scripts/build_artvip_index.py --cache <dir>`（USDを約5 GB取得する）
- IsaacアセットをローカルやNucleusに置いている場合は`ISAAC_ASSETS_ROOT`にそのルート（`Isaac/`の親）を指定する。未設定なら公開のURLを参照する。
- 床・壁の材質は、Isaac Sim同梱のMDLとCC0のPBR（ambientCG・Poly Haven）の索引から選ぶ。`AGENTIC_SIM_WORLD_GEN_MDL=0`でMDLを、`AGENTIC_SIM_WORLD_GEN_PBR=0`でPBRを検索しない。
- 同梱の索引（`src/agentic_sim_world_gen/data/*.gz`）はアセットの名前・寸法・URLの一覧で、アセット本体は含まない（出どころは[NOTICE](NOTICE)）。

### 手持ちのUSDフォルダ

手持ちのUSDフォルダは`AGENTIC_SIM_WORLD_GEN_SOURCES=+local:/data/usd_assets`で既定の検索元に足せる。
`agentic-sim-world-gen index /data/usd_assets --list`で索引を作り、中身を確認できる（初回は全ファイルを読むので時間がかかり、以後は変更分だけ読む）。
ライセンスはフォルダ内のLICENSE / COPYINGから推定する。確実にするには、フォルダに`agentic-sim-world-gen.json`を置く（近いフォルダの設定が優先）：

```json
{"license": "CC-BY-4.0", "author": "ACME", "tags": ["kitchen"], "exclude": ["*_lod*.usd"]}
```

SimReady形式のアセットフォルダ（`asset.json`つき）は、その情報も読む。

## 間取り図・屋外・人・ライブモード

### 間取り図

`agentic-sim-world-gen plan examples/plans/1ldk.json -o out/1ldk_plan`で読み込む（DXFはextra `dxf`、IFCは`ifc`が要る。`uv sync`に`--extra dxf --extra ifc`を足す）。
出力のplan.jsonを`room.plan_file`に指定すると、部屋（ゾーン）ごとに壁際へ配置でき、ドアの前は空き、USDの壁には開口が開く。
形式は`src/agentic_sim_world_gen/scene/plan.py`のdocstring。
IFCの家具は、BIMの位置・向きのままアセットに置き換えられる。

### 屋外

`room.outdoor=true`にすると、width×depthが敷地になる。置けるのは次の2つ：

- areas：道路・歩道・芝など。ゾーンとして壁際配置に使える（歩道は縁石の高さ、道路には物を置かない）
- buildings：建物（箱）

照明はmorning（朝）/ sun（昼）/ overcast（曇り）/ dusk（夕方）/ street_night（夜）で、空にはIsaac Sim同梱のHDRIを使う（自分で用意したHDRは`sky`にパスを渡す）。例：`agentic-sim-world-gen resolve examples/outdoor_yard.json -o out/outdoor_yard`。

### 人を歩かせて座らせる

specに`"actors": true`を書くと、`compose`の最後にナビメッシュ（床全体の`NavMeshVolume`、`excludeRigidBodies=0`、`agentMinRadius=0.15`）が入り、
`"seat": {"spots": 1|2, "hips_z": 0.52}`を付けた物（椅子は1、ボックス席は2）に omni.anim.behavior の`Sit`エフェクターが付く。
seatの物は`fixed`（動かない）になる。指定しなければ何も変わらない。
2 台以上のロボットを同時に走らせるには、[2 台以上のロボットを同時に走らせる](docs/use-ros2-experiments.md#2-台以上のロボットを同時に走らせる)を見る。人が歩き回る中で Nav2 を試すには、[人が歩く中で Nav2 を評価する](docs/use-ros2-experiments.md#人が歩く中で-nav2-を評価する)を見る。Nav2 が失敗するシーンを探して試験に残すには、[Nav2 が失敗する小さいシーンを探す](docs/use-ros2-experiments.md#nav2-が失敗する小さいシーンを探し試験として残す)を見る。

### ライブモード

Isaac Simを`--enable isaacsim.code_editor.python_server`付きで起動しておくと、`agentic-sim-world-gen check out/study --live`（MCPでは`live=true`）が
その画面でシーンを開いて物理を回し、問題のある物を選択状態にする（2回目以降は約8秒。headlessは毎回約32秒）。
Isaac Simが起動していなければheadlessで動く。接続先は`AGENTIC_SIM_WORLD_GEN_ISAAC_LIVE`（既定`127.0.0.1:8226`）。
python_serverは任意のコードを実行するので、127.0.0.1以外で待ち受けない。

## 制約と既知の問題

- Isaac Simを使う操作（`check_in_isaac`・`view_fronts`・`generate_data`・`compare_photo`など）はUbuntuのみ。GPUの無いMac / PCでは検索・プレビュー・USD出力まで：[Getting Started「1. 必要なもの」](docs/getting-started.md#1-必要なもの)
- 確かめた環境はIsaac Sim 6.1のpip版（Ubuntu 24.04）だけ。スタンドアロン版・ほかのバージョン・Windowsは未確認：上の「[動作環境](#動作環境)」
- 該当するアセットが無い時は近いもので代用し、そう報告する。3Dの生成はしない：[Getting Started「4. Claude Codeで最初のワールド」](docs/getting-started.md#4-claude-codeで最初のワールド)
- 画像・PDFの間取り図はエージェントがなぞってJSONにする（自動の読み込みはJSON / DXF / IFC）：[Getting Started「6. 他の入力」](docs/getting-started.md#6-他の入力)
- Isaac Simを起動したままにするワーカーは、待機中もGPUメモリを数GB使う：[仕組み「Isaac worker」](docs/architecture.md#isaac-worker)
- 安いモデル（`--model sonnet`）での出来は比べていない：[Getting Started「4. Claude Codeで最初のワールド」](docs/getting-started.md#4-claude-codeで最初のワールド)
- ライブモードのpython_serverは任意のコードを実行するので、127.0.0.1以外で待ち受けない：上の「[ライブモード](#ライブモード)」

## ドキュメント

| 読む人 | ファイル | 内容 |
|---|---|---|
| 使う人 | [docs/getting-started.md](docs/getting-started.md) | はじめての方向け：インストールから最初のワールドまで（どの形で動かすかの選び方も） |
| | [docs/use-local.md](docs/use-local.md) | 全部手元：画面のあるUbuntu＋RTXの1台で使う（ライブモードも） |
| | [docs/use-ssh.md](docs/use-ssh.md) | ssh先：GPU機はLANのUbuntu、手元のMacなどからsshとブラウザで使う |
| | [docs/use-cloud.md](docs/use-cloud.md) | クラウド：画面のないGPUインスタンスに、手元からsshとブラウザで使う |
| | [docs/use-ros2.md](docs/use-ros2.md) | ROS 2で使う(プレビュー)：シーンにTurtleBot3・Nova Carter・腕付きのRidgeback Franka・台車を持ち上げるiw.hub・自分のURDFのロボットを置き、ROS 2 JazzyのパッケージにしてIsaac SimでNav2を動かす |
| | [docs/cli.md](docs/cli.md) | CLIリファレンス：全サブコマンドと引数（parserから自動生成） |
| 仕組みを知りたい人 | [docs/architecture.md](docs/architecture.md) | 全体の流れ・データの形・検索・レイアウト・検証・USD・Isaac Sim・対話・写真からの推定を図で |
| 開発する人 | [docs/contributing.md](docs/contributing.md) | 開発に参加する：セットアップ・テスト・どこに何があるか・プルリクエスト・プロジェクトページ・GitHub Actions |
| | [CLAUDE.md](CLAUDE.md) | このリポジトリで開発するエージェント向けの前提・規約・環境変数 |

手引きの英語版は[docs/en/](docs/en/getting-started.md)にある。

## ライセンス

コードは[Apache License 2.0](LICENSE)（[NOTICE](NOTICE)）。次の物は別の条件：

- **アセット**：このリポジトリには含まない。生成したワールドが参照するアセットは、それぞれのライセンス（シーンの`LICENSES.md`）
- **画像**（`docs/images`・`src/agentic_sim_world_gen/data/moods`）：写っているアセットはそれぞれのライセンス（倉庫のデモは上のCC BY 4.0の表示）
- **同梱の索引**（`src/agentic_sim_world_gen/data/*.gz`）：名前・寸法・URLの一覧。出どころは[NOTICE](NOTICE)
- **作例の写真**（`examples/photos`）：Wikimedia CommonsのCC0（[SOURCES.md](examples/photos/SOURCES.md)）
- **任意の依存**：IFCの読み込み（extra `ifc`）はLGPL-3.0-or-laterの[IfcOpenShell](https://ifcopenshell.org/)を使う（同梱せずimportするだけ）
- **任意のモデル**（同梱しない。許可したときだけ取得する）：テイスト検査の[SigLIP 2](https://huggingface.co/google/siglip2-so400m-patch14-384)（Apache-2.0）、写真の奥行きの[MoGe-2](https://huggingface.co/Ruicheng/moge-2-vits-normal)（MIT）
