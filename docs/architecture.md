# agentic-sim-world-genの仕組み

この文書は、コードを開く前にagentic-sim-world-gen全体の流れをつかむためのものです。
使い方は[getting-started.md](getting-started.md)にあります。

各節は「図 → 短い説明 → 関係するファイル」の順に書いています。図に出てくる名前（関数・ファイル・MCPツール・primのパス）はコードにある名前です。

目次

1. [全体の流れ](#1-全体の流れ)
2. [データの形](#2-データの形)
3. [アセット検索](#3-アセット検索)
4. [レイアウト](#4-レイアウト)
5. [検証](#5-検証)
6. [USDの合成](#6-usdの合成)
7. [Isaac Sim側](#7-isaac-sim側)
8. [対話の流れ](#8-対話の流れ)
9. [写真から部屋を推定](#9-写真から部屋を推定)

---

## 1. 全体の流れ

```mermaid
flowchart TD
    subgraph inputs["入力"]
        nl["言葉の指示"]
        photo["写真"]
        plan["間取り図JSON / DXF / IFC"]
        ref["参考画像"]
    end

    nl -->|"plan_questionsの既定＋Claudeが英訳して書く"| spec["SceneSpec"]
    photo -->|"fit_photos"| spec
    plan -->|"import_floor_plan → room.plan_file"| spec
    ref -->|"InputRef kind=referenceのtaste"| spec

    spec -->|"create_scene"| search["候補検索 _find_candidates"]
    search --> resolved["ResolvedScene<br/>scene.resolved.json"]
    resolved -->|"density"| decor["小物・店の陳列<br/>_apply_density"]
    decor --> resolved
    resolved -->|"保存のたびに"| solve["レイアウトsolve"]
    solve --> autofix["直し方が決まっている問題を直す<br/>_auto_fix"]
    autofix --> checks["静的チェック・使い勝手"]
    checks --> preview["プレビュー<br/>candidates.html / layout.svg / preview.html"]
    preview -->|"合意したらfinish（compose_scene）"| usd["scene.usda"]
    usd -->|"finish（check_in_isaac）"| isaac["Isaac Simで物理settle＋撮影<br/>check.json / check.png"]
    isaac --> fix{"問題あり？"}
    fix -->|"はい：set_layout / select_asset / set_colliderなど"| resolved
    fix -->|"いいえ"| report["finishの結果（指示との突き合わせ・ライセンス）→ 報告"]
```

### 入力からSceneSpecへ

どの入力も、いったん**SceneSpec**（部屋と物の指定を書いたJSON）に集まります。
言葉の指示からSceneSpecを書くのは呼び出し側のClaudeで、サーバー側にLLMはありません。検索クエリは英語で書きます（英訳が検索の精度に最も効く）。

指示に無い項目（広さ・入口・レジの位置など）は、`plan_questions`が場所ごとに返す既定で埋めて叩き台を作り、推測として記録します（[8. 対話の流れ](#8-対話の流れ)）。
既定で埋める代わりに、次の3つの進め方もあります。

| こんなとき | 進め方 | 名前 | 記録のされ方 |
|---|---|---|---|
| 広さが指示に無い | 叩き台を1つ作る代わりに、広さだけを変えた3案の上面図を並べて選んでもらう | `create_scene(drafts="size")`・`propose_drafts` | 推測ではなく「選んだ」 |
| 家・オフィス・学校・研究室 | 広さや人数ではなく「誰が・何人で・何をする場所か」を聞き、広さ・主な家具・数を表から逆算する | `scene/activity.py`の`derive_activity` | 根拠「活動から」の推測 |
| 叩き台に理由の無い「違う」が返った | 今の案と1つの軸（広さ・物の量・雰囲気・配置の型）だけを変えた案を並べて「どちらが近いか」を聞き、2〜3回で違っていた軸を絞る | `propose_contrast`・`choose_contrast` | |

### ResolvedSceneと保存のたびの処理

`create_scene`が物ごとにアセットを検索して候補を付けたものが**ResolvedScene**で、シーンのディレクトリの`scene.resolved.json`に保存されます。
以後のツール（`set_layout`、`select_asset`、`set_room` …）はどれも、このファイルを読んで変えて保存します。保存（`service._save`）のたびに次を行います。

1. 天井のある事務所・教室・店などで、場所の器具（`Room.fixtures_from="place"`、新しいシーンで誰も器具を決めていない時に付く）を見直す（`_default_fixtures`）。
   器具はプリセットの裸の光と同じ格子に立つ。場所・照明が変われば付け替え、天井を外した時・天井付けの照明器具の物がある時は外す。決めた器具と`fixtures: false`には触らない。
2. レイアウトを解き直す（`solve`）。
3. 直し方が1つに決まる問題をサーバーが直す（`_auto_fix`）。対象は、狭い通路（`narrow_aisle`）、近すぎる関節付きの椅子どうし（`too_close`）、足の無いTV（`tips_over`）です。
   検査が`Issue.fixes`に付けた直し方をシーンの写しに当てて解き直し、その問題が消えて新しい問題が1つも増えない時だけ採用します。ユーザーが置いた物と、その呼び出しが動かした物は動かしません。
   直した内容は、結果の`auto_fixed`、仮定の「自動で直した」、プレビューの変更履歴に出ます。
4. 静的チェックと使い勝手の検査をする（[5. 検証](#5-検証)）。
5. プレビューを書き直す。

1回の保存の中では、同じシーン（仮定の行は見ない）を`solve`し直さず前の答えを使います（`solver.remembered`）。解いた状態は解いても同じなので、3と4の`solve`は2で解いた結果を使います。使い勝手の検査も同じで、3と4が同じシーンに対して2回する分を1回にします（`solver.recall`）。

### create_sceneとfinish

よく続けて呼ぶ処理は、1回の呼び出しにまとめてあります（個別のツールも残っています）。

- `create_scene`（MCPツール。中身は`service.start_scene`）：シーンを作った後、用途の記録（`purpose`）・窓の作り込み（`windows`）・プレビューを開く（`preview`）・叩き台の3Dの撮影（`draft`）まで進めます。`skip`で一部を飛ばせます。
- `finish`：ユーザーが合意した後の仕上げです。USDを書き（`compose_scene`）、Isaac Simの物理を回して確かめ（`check_in_isaac`）、指示との突き合わせとライセンスの一覧まで返します。
  問題があれば`stopped`で止まるので、直してもう一度`finish`を呼びます。これが修正ループです。

```mermaid
flowchart TD
    f["finish"] --> iss{"配置のissuesや<br/>未選択の配置案がある？"}
    iss -->|"ある"| s1["stopped=issues / layout_options"]
    iss -->|"無い"| gate{"窓の外が灰色（siteもwindow_viewの仮定も無い）？<br/>写真と比べていない（比較の回数が残りIsaac Simがある）？"}
    gate -->|"はい"| s0["stopped=window_view / compare"]
    gate -->|"いいえ"| comp["compose_scene<br/>（scene.usdaが古いときだけ）"]
    comp -->|"失敗"| s2["stopped=compose"]
    comp --> isaac{"Isaac Simがある？"}
    isaac -->|"無い"| lic
    isaac -->|"ある"| chk["check_in_isaac<br/>（前回passedから変わっていなければ使い回す）"]
    chk -->|"verdictがfailed / needs_fix"| s3["stopped=check"]
    chk -->|"draft=true"| dr["叩き台の撮影だけで終わる"]
    chk -->|"passed"| req["check_request<br/>指示の項目を測り直す"]
    req --> lic["license_report<br/>ライセンスの一覧"]
    lic --> done["done（unmetの項目が無ければtrue）<br/>Isaac Simが無ければunverifiedに物理を挙げる<br/>report_must_includeに報告で触れること"]
```

編集ツールの結果（`service.reply`）は、前回の結果から変わったところだけを返します。
ステータスのヒント（`*_hint`・`*_next`・`substitute`）も同じで、前回と同じ文面なら本文を送らず、上の方の`open_hints`にキーと最初の一文を並べます。
ツール自身の`hint` / `next`は毎回送ります。前回の結果を別のサーバープロセスが返していたら（新しいセッション）、全部を全文で送ります。
並びは言語→`issues`→`open_hints`→新しいヒント→残り（`usability`は先頭5件と`usability_more`）。
読み流されたヒントのうち、窓の外と写真の比較は`finish`で止め（`stopped`）、報告に要るもの（usabilityの件数・種類、代用、見送った小物、
アセットの無い窓・カーテン、写真で位置の分からない家具）は`finish`の`report_must_include`に挙げます。

関係するファイル
- [src/agentic_sim_world_gen/service/](https://github.com/atinfinity/agentic-sim-world-gen/tree/main/src/agentic_sim_world_gen/service)：CLIとMCP共通の操作。パッケージで、共有の部分は`__init__.py`（`_save`・`compose_scene`など）、ほかは`mutate.py`（`create_scene`・`start_scene`・`finish`など）、`isaac.py`（`check_in_isaac`など）、`edits.py`・`fixes.py`・`photos.py`・`read.py`・`map3d.py`（`map_3d`）・`moveit_scene.py`（`moveit_scene`）に分かれています
- [src/agentic_sim_world_gen/mcp_server.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/mcp_server.py)：MCPサーバー（ツールはserviceの関数を呼ぶだけ）
- [src/agentic_sim_world_gen/cli.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/cli.py)：CLI（`agentic-sim-world-gen ...`）
- [.claude/skills/world-gen/SKILL.md](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/.claude/skills/world-gen/SKILL.md)：Claudeが従う手順

## 2. データの形

図には主な項目だけを載せています（全項目は`scene/spec.py`と`assets/record.py`）。

```mermaid
classDiagram
    class SceneSpec {
        name
        room
        objects
        inputs
        sdg
        purpose
        mood
        photo_aisle
        assumptions
        requirements
        layout_options
        notes
    }
    class Room {
        place
        width / depth / height
        floor / walls / ceiling
        lighting / fixtures
        openings
        columns / levels / stairs
        plan
        density
        goods / goods_words
        outdoor / site
    }
    class ObjectSpec {
        id
        query / alt_queries
        min_size / max_size
        layout
        array
        fill
        position / facing_deg
        variants / tint / screen
        collider
        decor
    }
    class Layout {
        against_wall / along
        in_front_of
        next_to / side
        on
        facing
        center / ceiling
        gap
    }
    class InputRef {
        kind
        camera
        taste
    }
    class ResolvedScene {
        spec
        placements
    }
    class Placement {
        object_id
        selected
        candidates
        size_misses
    }
    class AssetRecord {
        source / uri
        bbox_min / bbox_max
        up_axis / meters_per_unit
        license
        thumbnail_url
        variant_selections
        shelves / hooks / screens
    }
    SceneSpec *-- Room
    SceneSpec *-- "0..*" ObjectSpec
    SceneSpec *-- "0..*" InputRef
    ObjectSpec o-- Layout
    ResolvedScene *-- SceneSpec
    ResolvedScene *-- "0..*" Placement
    Placement --> "0..*" AssetRecord : candidates
```

| クラス | 中身 |
|---|---|
| **SceneSpec** | ユーザーの指示そのもの。部屋・物・入力・用途`purpose`・雰囲気`mood`・仮定・指示の項目・プレビューのメモ`notes`。アセットの選択は含まない |
| **Room** | 矩形の部屋（`width`・`depth`）、間取り（`plan`）、屋外（`outdoor`）のどれか。場所の種類`place`（home・office・店の種類`STORE_PLACES`など）、床・壁・照明・開口・柱・段差・密度もここに持つ。表に無い業種の店の商品は`goods`、屋内の部屋の外まわり（歩道・駐車場・隣の建物）は`site` |
| **ObjectSpec** | 置きたい物1つ。英語の`query`と、置き方を関係で書く`layout`（座標はsolveが決める）。同じ物の並びは`array`、棚への陳列は`fill`。密度に応じて自動で足した物は`decor=true`（idは`decor_*`） |
| **ResolvedScene** | SceneSpecに、物ごとの**Placement**（候補アセットの一覧と、選んだ候補の番号`selected`）を足したもの |
| **AssetRecord** | 検索で見つかったアセット1つ。bbox・軸・単位・ライセンス・サムネイルなど、配置と合成に要る情報を持つ |

シーンとは「`scene.resolved.json`のあるディレクトリ」のことです。そこにできる主なファイル：

```
<scene>/
  scene.resolved.json   シーンの本体（SceneSpec＋候補＋選択＋計算した位置）
  candidates.html       候補アセットの一覧
  layout.svg            上面の配置図
  preview.html / preview.json   ライブプレビューのページと更新の印
  .history/NNNNNN.json.gz       保存ごとの scene.resolved.json（直近 30 件。取り消し・「ここに戻す」・restore が読む）
  scene.usda            Isaac Sim 用のワールド
  check.json / check.png / check.gif   Isaac Sim の物理チェックの報告とスクショ
  check_orbit/NN.jpg    周りから撮った画像（プレビューで回して見る）
  LICENSES.md           アセット・材質・入力写真のライセンスと帰属表示
  surfaces.json         床・壁・天井の材質の検索結果
  layout_options/       配置案・叩き台 3 案の上面図と summary.json
  taste_pool.json       テイスト検査の比較用の候補
  plan.json / plan.svg  間取り図を読み込んだとき
  inputs/               入力の写真（出典は <stem>.source.json）
  photo_fit.json / compare.png   写真から推定したときの結果と見比べ
  nav/                  ロボット用のナビ地図（map.pgm・map.yaml、nav_map）、goals.json・goals.png・places.json・robot.json・nav2/（launch.py・run_goals.py・goals.yaml）、keepout_mask・speed_mask の pgm・yaml（区域があるときだけ）、slam_truth の pgm・yaml と slam_eval の json・png（SLAMの地図の採点）、world.sdf（同じ材料のGazeboのワールド）、map3d の pcd・bt・json（3Dの点群とOctoMap）、`<名前>.building.yaml`・rmf_map.png（Open-RMFの建物地図、`rmf-map`）
  moveit/               `<名前>.scene`（MoveIt 2の衝突物、`moveit-scene`）と`<名前>.json`（座標系と、どの版のシーンから作ったか）
  variants/             シーンのバリエーション（make_variants。元のシーンに nav/ があれば1件ごとに nav/ も。isaac=true の地図は除く）
  moved/                地図を作った後に家具が動いた写し（moved-copies、NN = 動いた数。nav/・ros/ は元のまま、moved.json に動かした物と塞がった場所）
  language_tasks/       言葉の指示の課題 tasks.json（指示だけ）と answers.json（答え。language-tasks）
  sdg/                  合成データ
```

関係するファイル
- [src/agentic_sim_world_gen/scene/spec.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/scene/spec.py)：SceneSpec・Room・ObjectSpec・Layout・ResolvedScene・Placement
- [src/agentic_sim_world_gen/scene/plan.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/scene/plan.py)：開口（Opening）・間取り（FloorPlan）
- [src/agentic_sim_world_gen/assets/record.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/record.py)：AssetRecord
- 出力の説明：[getting-started.md「7. 出力」](getting-started.md#7-出力)

## 3. アセット検索

```mermaid
flowchart TD
    obj["ObjectSpecのquery＋alt_queries"] --> prov["get_provider<br/>CompositeProvider"]
    prov --> src1["SimReadyCentralProvider<br/>同梱の索引（オフライン検索）"]
    prov --> src2["IsaacIndexProvider<br/>isaac_6.1.jsonl.gz"]
    prov --> src3["LocalFolderProvider<br/>local:dirの索引"]
    prov --> src4["PolyHavenProvider<br/>polyhaven_models.jsonl.gz"]
    prov --> src5["ArchVisProvider<br/>archvis.jsonl.gz"]
    prov --> src6["USDCraftProvider<br/>usdcraft.jsonl.gz, usdcraft_daily.jsonl.gz (+usdcraft)"]
    prov --> src7["ArtVIPProvider<br/>artvip.jsonl.gz (+artvip)"]
    src1 --> merge["ソースの結果をまとめる<br/>同名ファイルは先のソースが勝つ"]
    src2 --> merge
    src3 --> merge
    src4 --> merge
    src5 --> merge
    src6 --> merge
    src7 --> merge
    merge --> size["サイズの絞り込みfits<br/>min_size / max_size"]
    size --> qmerge["クエリごとの結果をまとめる<br/>同じアセットは順位の良い方"]
    qmerge --> rr["rerank：名詞の一致でスコア<br/>weak＝たぶん別物"]
    rr --> drop{"強い一致がある？"}
    drop -->|"ある"| keep["weakを外す"]
    drop -->|"無い"| sub["全部weakのまま残す<br/>substitute＝代用"]
    keep --> order["合わない物を後ろへ<br/>（下の表）"]
    sub --> order
    order --> cands["Placement.candidates"]
    cands -->|"view_candidates"| img["Claudeがサムネイルで判断"]
    img -->|"select_asset / research_object"| cands
```

1. **検索**：物ごとに`query`と`alt_queries`（英語の類義語）で、設定されたすべてのソースを検索します。
   ソースは環境変数`AGENTIC_SIM_WORLD_GEN_SOURCES`で選びます（既定はSimReady Central・Isaac同梱・Poly Haven・Omniverse ArchVis。`+local:<dir>`・`+usdcraft`・`+artvip`で既定に足す）。
   1回の呼び出し（`create_scene`・`add_objects`）で要る検索は先にまとめて並列に投げます（`service._searching`）。SimReady Centralは同梱の索引（NVIDIA公式のSimReadyリポジトリから作った、Apache-2.0、コミット固定）を読むので、通信も検索結果のキャッシュも要りません。
   索引の行には面数が無く（`polygons`はnull）、パッケージ内のUSDの合計バイト`usd_bytes`があります（HFのtree APIの`size`。メッシュはダウンロードしません）。読み込むとき`polygons`がnullなら、`usd_bytes`を`BYTES_PER_FACE`・`BYTES_PER_FACE_USDA`で割って面数の見積もりにし、`raw["polygons_from"]="usd_bytes"`を付けます。
   見積もりは陳列・描画の上限（`_light_stock`・`draw_load`）が使います。スキャンの重い物（ラケット約210万面、フットボール約150万面）にも効き、specに書いた商品も、最初から10万面以下の候補で始まります。`usd_bytes`の無い行は`UNKNOWN_FACES`（5000）のままです。
   関連：係数の根拠は[simready_central.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/providers/simready_central.py)のコメント、重い物の順位下げ（`heavy_faces`）が実測の面数だけを見る理由と保存済みシーンの扱いは`service/__init__.py`の`heavy_faces`のコメントにあります。
2. **サイズ**：`min_size` / `max_size`（footprintの長辺・短辺・高さ）から外れる物を落とします（`fits`）。アセットの向きには依りません。

   ![fits：同じ机は0°でも90°でも合い、高さで外れる](images/arch_size_fits_ja.svg)
3. **再ランク**（`rerank`）：クエリの最後の名詞（物そのもの）が、アセットのclass・tags・caption・nameに名詞として出るかで点を付けます。
   たとえば「desk lamp」は机ではなく、「coffee table」はdining tableの代わりにならない（どちらもweak）。アセットのカード（`assets/cards.py`）に見て確かめた種類`kind`があれば、ラベルよりそちらを使います。
   強い一致が1つでもあればweakは一覧から外し、全部weakなら「該当なし＝代用」として残します。
   形・つくりの語（round・oval・rectangular・upholstered・glass）はグループで照らし合わせ、合えば加点、逆の形（楕円を頼んで四角）なら減点します。
4. **後ろへ回す**：合わない物も消さずに、次の表の上の行ほど後ろへ回します。

   | 印 | どんな物か | 例 |
   |---|---|---|
   | `too_tall` | 天井より上に出る | |
   | `off_size` | サイズの指定が無いとき、種類の標準サイズ（`assets/sizes.py`の`TYPICAL`）から大きく外れる | 「cardboard box」にパスタの箱 |
   | `off_place` | 場所（`Room.place`）に合わない分野のアセット（`assets/domain.py`） | 家に病院のベッド |
   | カードの`physics_issue` | 自分の落下テストに失敗したアセット | |
   | `heavy` | 大きさの割に面が多すぎる | |
   | `_wrong_picture` | 絵柄が別の店のもの。並びの段ではなく、スコアを少し下げるだけ（`PICTURE_PENALTY`） | ドラッグストアに書店のレジ看板 |

5. **見つからない時**：全部が代用のときは、種類の表（`assets/kinds.py`、MCP `kind_availability`）を引いて、その種類がどのソースにも無いか（`not_in_catalog`）を返し、探し直しを止めます。
   全部weakでサイズの指定があるときは、サイズで落とした強い一致を`Placement.size_misses`に挙げます（指定を広げる手がかり）。
   足りなかった物は保存のたびにシーンごとに`AGENTIC_SIM_WORLD_GEN_CACHE/missing/`へ記録され（`missing.py`）、`agentic-sim-world-gen missing`で多い順に見られます。
   無いので外した物（`remove_object(no_asset=true)`）と、報告だけの物（`note_missing`）も残ります。アセットを足したら`agentic-sim-world-gen missing --recheck`で探し直し、見つかった物は別の欄に移ります（`missing-found.json`）。
   公式のSimReadyの索引で答えられない検索と種類は、[scripts/search_eval/data/simready_gaps.json](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/scripts/search_eval/data/simready_gaps.json)に記録しています。
   それぞれ`fixed`（種類の合う資産が上位5件に入る。どのソースかも記録）か`absent`（索引に無い）かと、注釈が付いています。
6. **最後の判断**：Claudeが`view_candidates`（サムネイル画像を返す）で決めます。メタデータだけでは色・素材・形が分からないためです。

関係するファイル
- [src/agentic_sim_world_gen/assets/providers/base.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/providers/base.py)：`AssetProvider`プロトコル・`fits`
- [src/agentic_sim_world_gen/assets/providers/composite.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/providers/composite.py)
- [simready_central.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/providers/simready_central.py)
- [isaac_index.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/providers/isaac_index.py)
- [local_folder.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/providers/local_folder.py)
- [polyhaven.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/providers/polyhaven.py)
- [archvis.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/providers/archvis.py)
- [usdcraft.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/providers/usdcraft.py)・[usdcraft_soft.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/usdcraft_soft.py)：柔らかい物を1つの剛体にするレイヤー
- [artvip.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/providers/artvip.py)
- [src/agentic_sim_world_gen/assets/sizes.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/sizes.py)：`TYPICAL`（種類ごとの標準サイズ）・[kinds.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/kinds.py)：種類の表
- [src/agentic_sim_world_gen/assets/rerank.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/rerank.py)：`rerank`・`score`・`noun_last`
- [src/agentic_sim_world_gen/assets/cards.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/cards.py)：アセットごとのカード（`of`・`physics_issue`・`brief`）。データは`src/agentic_sim_world_gen/data/asset_cards.jsonl.gz`、作り直しは`scripts/build_asset_cards.py`
- [src/agentic_sim_world_gen/assets/domain.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/domain.py)：`off_place`
- [src/agentic_sim_world_gen/service/__init__.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/service/__init__.py)：`get_provider`・`_find_candidates`・`_wrong_picture`、[src/agentic_sim_world_gen/service/edits.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/service/edits.py)：`research_object`

## 4. レイアウト

```mermaid
flowchart TD
    room["Room"] --> geom["RoomGeometry<br/>walls・faces・obstacles・zones"]
    objs["ObjectSpec.layout"] --> order["_order<br/>相手を先に解く"]
    order --> rel{"関係の種類"}
    geom --> rel
    rel -->|"against_wall"| wall["壁面faces_forに背を付ける<br/>alongで位置・後の物の幅を残す"]
    rel -->|"in_front_of"| front["相手の正面に立ち、相手を向く"]
    rel -->|"next_to＋side"| side["相手の横に同じ向きで"]
    rel -->|"on"| on["相手の上面に載せる<br/>zが決まる"]
    rel -->|"facing・center"| face["向き・部屋の中心"]
    frame["frame.py<br/>正面は +X、例外はKNOWN_FRONTS"] --> front
    frame --> face
    wall --> pose["position / yaw_deg / z"]
    front --> pose
    side --> pose
    on --> pose
    face --> pose
    pose --> arr["array.instances<br/>ラック列・机の島"]
    pose --> fill["fill.slots<br/>棚板に商品を並べる"]
    pose --> dec["decor.plan<br/>密度に応じた小物・店の棚の陳列"]
    win["fill_windows<br/>窓の開口に窓・カーテン"] --> pose
```

**RoomGeometry**は、矩形の部屋も間取りも屋外も同じ形で表します。

| 要素 | 中身 |
|---|---|
| 壁`walls` | 中心線と厚さ |
| 壁面`faces` | 物が背を付けられる内側の面。ドアの前は障害物（空き）で避ける |
| 障害物`obstacles` | 壁本体・ドアの前・柱`columns`・段差`levels`・階段・天井の梁や照明器具 |
| ゾーン`zones` | 間取りの部屋 |
| 外まわり（`site`があるとき） | 部屋の外壁・エリアの辺・建物の面と、エリア・建物の障害物。外の物のzoneは`outside`かエリアのID |

段差の上に中心がある物は、ソルバがその段差の高さに載せます。

![RoomGeometry：矩形の部屋と間取りの壁・壁面・開口・ゾーン・柱](images/arch_room_geometry_ja.svg)

- **solve**：`layout`の関係（`against_wall`・`in_front_of`・`next_to`・`on`・`facing`・`center`・`gap`）から位置・向き・高さを決めます。
  - 「机を先に、椅子を後に」という解く順は`_order`が決める
  - 壁沿いの物が重なったら、その物を同じ壁の先頭へ動かして解き直す（`RETRIES`回まで、部屋全体の重なりが減る間だけ。一番小さい回を残す）
  保存のたびに解き直すので、アセットを差し替えてサイズが変わっても配置が追従します。`move_object`で手で動かした物は`layout`が消え、座標のままになります。
- **正面の規約**：アセットの正面は+Xです（Isaac Sim 6.1で、約40点を4方向から描いて確認）。
  ForgeCADのアセット（作者または入手先がForgeCAD）は-Y向きです（`FORGECAD_FRONT_DEG`＝270。椅子の背もたれやトイレのタンクが+Y側にある）。
  例外は`KNOWN_FRONTS`・`KNOWN_FRONT_PATTERNS`に、手持ちのフォルダならagentic-sim-world-gen.jsonの`front`に、物ごとなら`front_offset_deg`に書きます。手で向きを決めるときは`facing_deg`（0＝東＝+X、90＝北＝+Y）。
- **繰り返し**：`array`はブロック全体を1つの物として置き、検証・プレビュー・USDではユニット（`<id>.r<row>c<col>`）に展開します。
- **陳列**：`fill`は、什器のジオメトリから見つけた棚板（`assets/shelves.py`）に商品を並べます。
  - 棚板に立つ薄い仕切りがあれば区画に分け、区画ごとに並べる。流し台の底（名前にbasin・drainの付く板）には並べない
  - 棚板・フックは、実際のジオメトリの原点とカタログのピボットの水平の差が0.01 m以上なら、その分だけ動かす（`service._shift_to_catalog_pivot`）。商品も同様に、実際の形の中心が棚の位置に来るよう置く（`AssetRecord.origin_delta`・`fill._pivot_offset`）
  - 陳列を載せる什器は、`fixed`を書かなければ固定（剛体なし。`ResolvedScene.is_fixed`、`fixed: false`で動く剛体のまま）。動いた什器はcheckのsummaryの`fixtures_moved`に出る
  - 薄くて背の高い商品（厚さ2 cm未満で厚さの8倍以上の高さ）を立てて並べると倒れるので、`thin_stock`の警告になる（`lay_flat`か`hang`にする）
  - 寝かせて並べた商品（`lay_flat`）の剛体には、コライダーのbbox中心を`physics:centerOfMass`に書く（`reset_parts.set_com`。立てた商品は対象外）
  - 複数の剛体でできた商品（ボトルとキャップ、箱とふたなど）を陳列するときは、1個を1つの剛体にまとめる（`reset_parts.one_body`）。別々の剛体のままだと、部品が押し合って棚から飛び散る。ふたやキャップは開かない
- **小物**：`Room.density`（sparse / normal / lived_in）に応じて、机に本、ソファの前にラグ、のような小物`decor_*`を`create_scene`が足します。問題が増える置き方は捨てます（`service._apply_density`）。
- **店の陳列**：店（`shop`と`STORE_PLACES`の25種：コンビニ・スーパー・ドラッグストア・書店・パン屋・自転車店・家具店など）では、同じ仕組みで空いている什器に商品を`fill`で並べます。
  商品は店の種類ごとの表（`decor.PRODUCTS`。冷蔵ケースは`COLD_PRODUCTS`、フックは`HANG`）から選び、隣の什器とは違う商品から始めます。
  表に無い業種では、`Room.goods`（商品の英語の検索語）・`goods_words`（業種の語）を名乗る商品だけを並べます（`decor.fits_goods`）。店の広さ・入口・レジなどの既定は`plan_questions`の表（`questions.STORE_SIZES`）にあります。
- **窓**：窓の開口は壁の穴でしかないので、`fill_windows`が窓のアセット`win_<id>`を足します。
  - 窓は開口に合わせて伸ばし（`fit_scale`）、店の幅1.8 m以上の窓はショーウィンドウにする
  - 家ではカーテン`curtain_<id>`、オフィス・学校・研究室・病院ではブラインド`blind_<id>`も足す（`covers="auto"`。`covers`で選び直せる）

`layout.svg`（上面図、矢印が正面）：

![layout.svgの例](images/gs_layout.png)

関係するファイル
- [src/agentic_sim_world_gen/layout/room.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/layout/room.py)：`RoomGeometry`・`Wall`・`Face`・`Obstacle`
- [src/agentic_sim_world_gen/layout/solver.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/layout/solver.py)：`solve`
- [src/agentic_sim_world_gen/layout/knee.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/layout/knee.py)：机の下に椅子を差し込む深さ（部品の高さの格子）
- [src/agentic_sim_world_gen/layout/frame.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/layout/frame.py)：正面方向（`asset_front_deg`・`yaw_for_facing`。壁に掛ける薄い物で記録が無ければ薄い方向）
- [src/agentic_sim_world_gen/layout/array.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/layout/array.py)・[fill.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/layout/fill.py)・[assets/shelves.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/shelves.py)
- [src/agentic_sim_world_gen/scene/decor.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/scene/decor.py)：`plan`・`PRODUCTS`・`fits_goods`
- [src/agentic_sim_world_gen/scene/columns.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/scene/columns.py)：柱・床の一部の仕上げ
- [levels.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/scene/levels.py)：段差・階段
- [fixtures.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/scene/fixtures.py)：天井の照明器具・梁
- [src/agentic_sim_world_gen/preview/layout2d.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/preview/layout2d.py)：layout.svg

## 5. 検証

```mermaid
flowchart TD
    scene["ResolvedScene"] --> v1["validate.check<br/>issues"]
    scene --> v2["usability.usability<br/>使い勝手の注意"]
    scene --> v3["request.evaluate<br/>指示との突き合わせ"]
    scene --> v4["taste.report<br/>テイストの外れ"]
    v1 --> i1["issuesの種類は下の表"]
    v2 --> i2["注意の種類は下の箇条書き"]
    v3 --> i3["met / unmet / unknown"]
    v4 --> i4["outliersとalternatives"]
    i1 --> st["statusとpreview.html"]
    i2 --> st
    i3 --> st
    i4 --> st
```

検査は4種類あり、扱いの強さが違います。

| 検査 | 何を見るか | 扱い |
|---|---|---|
| 静的チェック`validate.check` | 部屋からのはみ出し、物どうしの重なり（足元の多角形のSAT＋高さの範囲＝3D）、壁の中・ドアの前、天井より高い（`out_of_room`・`overlap 3D`・`hits_wall`・`blocks_door`・`too_tall`・`tips_over`など） | **issues**。0件になるまで直す |
| 使い勝手`usability` | 歩ける範囲・通路幅・物の前に立てるか・向きと距離（下の箇条書き） | 警告。理由があれば残してよい |
| 指示との突き合わせ`request.evaluate` | 指示を項目に分け、壁際・隣・個数・向き・ゾーン・上に載る、を配置から測る | `check_request`。報告の前に必ず回す |
| テイスト`taste.report` | 選んだアセットのサムネイルをSigLIP2で埋め込み、1つだけ見た目が浮いている物を探す | 警告。勝手に差し替えない |

![静的チェックの主なissueと、使い勝手のnarrow_aisle、許される椅子の差し込み](images/arch_validate_issues_ja.svg)

使い勝手の検査の中身：
- 床を格子にし、ドアから歩ける範囲を求めます。そこから、棚・レジなどの前に立てるかを見ます（`unreachable`・`no_front_space`）。
- 通路幅が場所に足りるかを見ます（用途`purpose`がamrならロボットの幅）。通路の幅は距離変換の地図1枚（`AisleMap`）から求め、最も狭い所の幅と場所を`narrow_aisle`に書きます。layout.svgには通路の中心線を幅に応じた色で描きます（赤＝通れない、橙＝狭い、緑＝通路、青＝広い）。
- 椅子と机・テレビの向きと距離（`chair_facing`・`tv_distance`）、窓をふさぐ背の高い物、店の空の棚（`empty_shelves`）、入口から見えないレジ（`register_hidden`）も見ます。
- `actors`を付けたときは、席の前の狭さと、席の前に動く物があるかも見ます（`seat_entry_gap`・`seat_front_movable`）。

椅子が机の下に入る重なりは、椅子の足元の短辺の60%まで許します（`tuck_pair`・`MAX_TUCK`）。ただしソルバは自分では差し込みません（差し込むのは`gap`を負にしたときだけ）。机の下に脚を入れる空間があるかはbboxから分からず、重なったまま物理を回すとPhysXが爆発するためです。

関係するファイル
- [src/agentic_sim_world_gen/layout/validate.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/layout/validate.py)：`check`・`Issue`・`overlap_depth`
- [src/agentic_sim_world_gen/layout/usability.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/layout/usability.py)：`usability`・`AisleMap`・`aisle_map`
- [src/agentic_sim_world_gen/layout/widths.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/layout/widths.py)：`edt`（距離変換）・`widest`（入口からの最も広い道）・`narrowest`・`ridge`（中心線）。usability・nav（`routes`）・layout2dが共有
- [src/agentic_sim_world_gen/layout/request.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/layout/request.py)：`evaluate`・`summary`
- [src/agentic_sim_world_gen/taste.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/taste.py)：`report`・`analyze`

## 6. USDの合成

```text
/World  defaultPrim、Z-up、metersPerUnit=1
├─ PhysicsScene
├─ Lights
├─ Room
│  ├─ Floor・ZoneFloors/id
│  ├─ Wall_S / Wall_N / Wall_W / Wall_E  開口があればPart_NN
│  ├─ Ceiling
│  ├─ Doors/id  自動ドア
│  ├─ Columns・Levels・Stairs・Railings  FloorAreas・CeilingFeatures
│  └─ Looks  Floor・Wall・Ceiling・SDG
├─ Objects
│  ├─ Objects/id  Xform：配置のxformOps＋customData
│  │  ├─ Asset  アセットの参照＋バリアントPhysX=Enabled
│  │  └─ Collider  物理の無いアセットだけ
│  └─ Objects/id  array・fillのグループ
│     └─ id_r0c0など  それぞれにAsset
└─ Cameras/id  写真と同じ視点
```

### 座標の規約

ステージは**Z-up、メートル**（metersPerUnit=1）で、defaultPrimは`/World`です。矩形の部屋の内側はx∈[0, width]、y∈[0, depth]で、床の上面がz=0です。

```
  y (北)
  ↑
depth ┌──────────── Wall_N ────────────┐
  │   │                                │
  │ Wall_W      部屋の内側           Wall_E
  │   │         床の上面z=0            │
  │   │                                │
  0   └──────────── Wall_S ────────────┘
      0 ─────────────────────────── width → x (東)

  facing_deg：0＝東（+X）、90＝北（+Y）。zは上向き
```

### 物のprimとxformOps

物は`/World/Objects/<id>`（Xform）の子`Asset`からアセットを参照します。参照を子に置くのは、アセット自身のルートの変換（cmのアセットのscale 0.01など）を消さないためです。外側のXformにxformOpOrderを書くと、同じprimに付いた参照のルートの変換は上書きされてしまいます。

外側のXformのxformOpsは、xformOpOrderでは下の図の「primの形」の順に並びます。点に効くのは逆の順（右から）で、アセットの点はまずpivotを原点へ動かされ、最後に部屋の中の位置へ移ります（図の1→6）。

![アセットの置き方：pivot・upAxis・scale・yaw・位置の順に効くxformOpsと、primの形](images/arch_object_transform_ja.svg)

式で書くと`p' = translate · rotateZ(yaw) · scale(mpu) · rotateX(90°, Y-upのとき) · (p − pivot)`です。
このほか、開口に合わせて伸ばす窓・カーテンには`rotateZ`の直後に`scale:fit`が、寝かせて陳列する商品（`fill.lay_flat`）には`layFlat`の一連のopsが入ります。

`array`・`fill`の物は`/World/Objects/<id>`がグループになり、その下のユニット（arrayは`<id>_r<row>c<col>`、fillは`<id>_<unit>_l<level>_<col>_<row>`）がそれぞれ上と同じ形で`Asset`を持ちます。

### 出典・物理・見た目

- **出典**：物のprimのcustomDataに、`agentic_sim_world_gen:source`・`agentic_sim_world_gen:uri`・`agentic_sim_world_gen:license`・`agentic_sim_world_gen:label`・`agentic_sim_world_gen:origin`（入手先と版）・`agentic_sim_world_gen:facing_deg`を書きます。ライセンスの一覧は`license_report`が`LICENSES.md`にまとめます。
- **物理**：アセットの`PhysX`バリアントを`Enabled`にすると、SimReadyのアセットに剛体とコライダーが付きます。
  物理の無いアセットには、bboxと同じ大きさの見えない固定の箱`Collider`を付けます（`collider`が`box`のとき、または`auto`で物理の無いことが分かっているとき）。生成したラグは、`box`のとき自身の板（実際の厚みと斜めの縁）がコライダーになります（ふだんは1 mmの板）。床・壁は静的なコライダーと摩擦のマテリアルを持ちます。
- **動かない物**：物の`fixed: true`（arrayは全ユニット）で、アセットと部品から`PhysicsRigidBodyAPI`を外し（`_make_fixed`、`usd/reset_parts.py`）、アセット内の全関節を無効にします。コライダーは残ります。`rigidBodyEnabled = false`だけでは足りません。止めただけの剛体は、人の回避（`omni.anim.behavior`）が動く物として避けるので、椅子が倒れ卓がずれました。固定かどうかはシーンに明示し、カテゴリ名からは決めません。customData `agentic_sim_world_gen:fixed`が目印です。
  既知の制限：同じインスタンス化アセットを`fixed`と非`fixed`で混ぜて置くと、両者が部品のプロトタイプを共有し、PhysXの`attachShape`エラーが出ます（動きには影響しません）。混在するときは`fixed`側の剛体の部品のインスタンスを開いて避けます（SimReadyのファイルキャビネットでIsaac Sim 6.1では9件→0件。`fixed`だけ・非`fixed`だけは0件のまま。`scripts/isaac/check_attach_shape.py`で数えられます）。剛体の部品より下の階層がインスタンスのアセットは共有が残ります。オフラインで未取得のhttpアセットは部品を読めず、ルートの剛体だけを外して`compose_scene`が警告します。
- **人が歩いて座る**（`actors`）：specに`actors: true`を書いたときだけ、`compose`の最後に`usd/actors.py`の`author`が人の歩く・座る下ごしらえを書きます。
  - 部屋の床全体（`RoomGeometry.slab`、厨房も含む）に`NavMeshVolume`（`NavMeshAreaAPI`・`nav:area=Walkable`）を書く
  - ルートレイヤーのcustomLayerDataの`navmeshSettings`は`excludeRigidBodies=0`と`agentMinRadius=0.15`（既定の0.2mだと、席の正面の通れる帯が細くなり、位置によっては消える。単位はメートル）
  - `seat {spots: 1|2, hips_z: 0.52}`を持つ物には、席ごとに`BehaviorPropAPI`と`Behavior/Sit_<k>`（`BehaviorTaskEffectors`）・`Sit_<k>_Hips`を書く
  - ボックス席（spots=2）の`Sit_0`は、部屋の外周から遠い側（`order_spots`。差が0.05m未満のときは向きの規則で決める）
  - `NavMeshExcludeAPI`は付けない（座らない椅子の上を経路が通るため）。代わりに`seat`を持つ物は`fixed`として扱う
  - `actors`を書かないspecの出力は変わらない
  この機能の例は`examples/small_restaurant.json`（卓4・椅子10席の飲食店）です。
- **床・壁・天井の見た目**：`Looks`の下のマテリアル（UsdPreviewSurface、テクスチャ、MDL）です。
  材質は、名前のプリセット（`scene/looks.py`）か、索引（Isaac Sim同梱のMDLの`materials.py`、CC0のPBR＝ambientCG・Poly Havenの`pbr.py`）から`select_surface`で選びます。見本の画像から床・壁・照明をまとめて選ぶのが`moods` / `apply_mood`（`scene/moods.py`）です。
- **物の色**：`tint`（`usd/tint.py`）で、アセットのファイルを変えずにシーンの側からマテリアルの色を上書きします（UsdPreviewSurface・OmniPBR・OpenPBR・MaterialX standard_surfaceの基本色。テクスチャには色を掛けます）。

関係するファイル
- [src/agentic_sim_world_gen/usd/compose.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/usd/compose.py)：`compose`・`build_room`・`build_site`・`_add_asset`・`add_box_collider`・`build_inputs`
- [src/agentic_sim_world_gen/usd/actors.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/usd/actors.py)：`author`・`navmesh_volume`・`add_sit`・`order_spots`。人（omni.anim.behavior）が歩いて座るための`NavMeshVolume`と`Sit`エフェクター。`compose.py`の`_note_seat`が`seat`の席を覚えて最後に渡します
- [src/agentic_sim_world_gen/usd/look.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/usd/look.py)：マテリアルと照明（`build_lights`）
- [src/agentic_sim_world_gen/materials.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/materials.py)・[pbr.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/pbr.py)・[scene/moods.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/scene/moods.py)：床・壁の材質の検索、雰囲気の見本
- [src/agentic_sim_world_gen/building.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/building.py)・[elevator.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/elevator.py)・[usd/building.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/usd/building.py)：複数の階をエレベーターでつなぐ
  - building.py：`building.json`の読み込みと、階どうしが合うかの検査。elevator.py：かごと乗り場の形（`nav.py`の地図・`preview`の配置図・USDで共通）
  - usd/building.py：各階の`scene.usda`を参照で積む。ドアのJointとセンサーはworld座標を持つので、その値だけ上書きする
- [src/agentic_sim_world_gen/usd/door.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/usd/door.py)・[window.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/usd/window.py)・[screen.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/usd/screen.py)：
  - door.py：自動ドアとエレベーターの乗り場の扉
  - window.py：アセットの無い窓の枠とガラス
  - screen.py：画面に画像
    - 宣言の無いテレビは、光るテクスチャのマテリアルを画面とみなす
    - テクスチャの無いlcdなどの画面は、正面に重ねた板に描く
    - オフィス・教室・ラボのモニター・テレビは、黒い画像で消す
- [src/agentic_sim_world_gen/assets/generic.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/generic.py)・[usd/board.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/usd/board.py)：どのソースにも無い黒板・ホワイトボードを箱で作る
  - 検索が`generic:`の候補を足し、composeが`assets/generic/`にUSDを書いて参照する。`local:`フォルダーの本物があればそちらが先
- ラグも同じ仕組み：[assets/rug.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/rug.py)（語・大きさ・CC0の素材の候補）と[usd/rug.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/usd/rug.py)（面取りの板＋厚さ1mmのコライダー）
  - 床に敷く物は`validate.flat`で重なり・通路・ドア前の検査から外す
- [src/agentic_sim_world_gen/assets/generic_curtain.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/assets/generic_curtain.py)・[usd/curtain.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/usd/curtain.py)：合うアセットが無い窓のカーテンを、レールに下がるひだ（波形）の布の面で作る（同じ`generic:`の仕組み、uri`generic:curtain?…`。幅と丈は窓に合わせてuriに書く）
- [src/agentic_sim_world_gen/license.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/license.py)・[origin.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/origin.py)：ライセンスと入手先

## 7. Isaac Sim側

Isaac SimはUbuntu（RTX）機にだけあり、agentic-sim-world-gen本体（usd-coreを使うPython）とは別のプロセスで動きます。
agentic-sim-world-genからIsaac Simを使う方法は、「スクリプトをIsaac SimのPythonで実行する」か「起動中のIsaac Simにコードを送る」かの2つです。

```mermaid
flowchart TD
    call["check_in_isaac"] --> live{"live=true？"}
    live -->|"はい"| risk{"物が重なっている？<br/>_live_risk"}
    risk -->|"重なりが無く、python_serverが応答"| lx["live_exec<br/>開いているIsaac Simの :8226へコードを送る"]
    risk -->|"重なりがある・応答が無い"| hl
    live -->|"いいえ"| hl["_run_isaac<br/>scripts/isaac/check_scene.pyをheadlessで<br/>（Isaac workerがあればそちらへ。下の図）"]
    lx --> core["check_core.run"]
    hl --> core
    core --> s1["open_stage：USDを開き参照の読み込みを待つ"]
    s1 --> s2["survey：剛体・コライダーを数える"]
    s2 --> s3["物理をstepsフレーム回す"]
    s3 --> s4["judge：unstable・sunk・no_collider・static"]
    s4 --> s5["check.png・check.gif<br/>draft=trueは物理なしで撮影だけ"]
    s5 --> s6["orbit：check_orbit/NN.jpg"]
    s6 --> rep["check.json → summarize_report"]
```

- **headless**：`check_scene.py`が自分で`SimulationApp`を立ち上げ、`check_core.run`を呼びます。Isaac SimのPythonは`ISAACSIM_PYTHON`（pip版）か、`ISAACSIM_PATH`のpython.shです。
- **SDFの上限**：`check_core.limit_sdf`は、SDFコライダーの数（剛体・静的の合計）が`SDF_LIMIT`=200を超えるとき、剛体の物（陳列の商品）から先にconvex hullにします（多い物から、同数は名前順）。静的な物（棚・壁）はSDFのままで、それでも超える時だけhullにします。
- **ライブモード**：`--enable isaacsim.code_editor.python_server`で起動したIsaac Simに、同じ`check_core`のコードを送ります。ユーザーの画面でシーンを開いて物理を回し、問題の物を選択状態にします。
  物が重なっているシーンはheadlessに回します。重なった物がPhysXで爆発すると、GUIのIsaac SimのGPU物理がそのセッションの間止まってしまうためです。
- **checkの中身**：物理を回す前後で剛体の位置を比べ、動いた・倒れた（`unstable`）、床に沈んだ（`sunk`）、当たり判定が無い（`no_collider`）、動かない固定物（`static`）を報告します。そのあと部屋を24方向から撮り、プレビューで回して見られるようにします。
- **用途のチェック**：シーンに用途があると、`service.isaac._purpose_probe`が`check_probe.json`（`agentic_sim_world_gen/purpose_check.py`）を書きます。ロボットの用途では、`nav/goals.json`が無い・シーンより古い・別の半径で作った時に先に`nav_map`を回します。落ち着いた後の場面で、`check_core.probe`が機体の幅の箱を経路に沿って掃引し、つかむ物のPhysXの質量を読み、SDGのカメラから対象へ光線を飛ばします。`purpose_check.judge`が結果を`blocked_paths`・`grasp_static`・`grasp_mass`・`not_seen`・`probe_failed`にし、物理の一覧と同じようにverdictに入り、プレビューの上面図でも囲みます。
- **結果**：`summarize_report`が物体IDごとの要約にし、`check_in_isaac`が`verdict`（`passed` / `needs_fix` / `draft` / `failed`）を付けます。`draft=true`は物理を回さず、叩き台の3Dを撮るだけです。

### Isaac worker

Kitの起動はdraftのcheckの約40 sのほとんどを占めます。`AGENTIC_SIM_WORLD_GEN_ISAAC_WORKER=1`にすると、最初の呼び出しで起動したheadlessのIsaac Sim（`scripts/isaac/worker.py`）を起動したままにし、以後の`check_scene.py`・`front_views.py`・`render_view.py`をそこで続けて実行します。
サーバーの既定は切ですが、`agentic-sim-world-gen workspace`で作った作業フォルダでは入です。待っている間もKit 1つがGPUメモリを数GB（3.8〜7.9 GB）持つので、MoGe（単眼の深度）の前に`isaac_worker.free_gpu()`で止めます（実行中の仕事は終わるまで待つ。次のIsaac Simの呼び出しで起動し直す、約11 s）。

```mermaid
flowchart TD
    req["_run_isaac → isaac_worker.run"] --> on{"AGENTIC_SIM_WORLD_GEN_ISAAC_WORKER=1で<br/>workerが実行できるスクリプト？"}
    on -->|"いいえ"| one["1回ずつ起動して実行（one-shot）"]
    on -->|"はい"| up{"workerが動いている？"}
    up -->|"いいえ"| start["worker.pyを起動<br/>spoolフォルダ（AGENTIC_SIM_WORLD_GEN_CACHE）で待つ"]
    start --> job
    up -->|"はい"| job["job_NNNNNN.jsonを置き<br/>reply_N.jsonを待つ"]
    job --> ok{"成功した？"}
    ok -->|"失敗・時間切れ・落ちた"| fail["workerを止める<br/>（PhysXの爆発後はGPU物理が壊れたまま）"]
    fail --> one
    ok -->|"成功"| cnt{"AGENTIC_SIM_WORLD_GEN_ISAAC_WORKER_JOBS<br/>（既定40）回に達した？"}
    cnt -->|"はい"| stop["workerを止める<br/>次の呼び出しで起動し直す"]
    cnt -->|"いいえ"| idle["次の仕事を待つ<br/>AGENTIC_SIM_WORLD_GEN_ISAAC_WORKER_IDLE（既定600 s）の間<br/>仕事が無いか、サーバーが終わると自分で止まる"]
```

workerがsignal 9（-9。メモリ不足でkillされた）で落ちたときは、one-shotでやり直しません（同じ重さでもう一度メモリを使い切るだけ）。結果の`isaac`の`mode`は`killed`になり、エラー文に「メモリ不足の可能性・同じcheckをやり直さない・`draw_load`を見る」が出ます。

workerは仕事ごとにステージを閉じ、その仕事のフォルダのレイヤーを読み直すので、前の仕事のものは残りません。どちらの方法で動いたかは結果の`isaac`（`mode`が`worker`か`one-shot`）に出ます。

### ほかのIsaac Simの処理

- `view_fronts`（`front_views.py`）：各物を想定した正面から撮ります。撮らない物を非アクティブにしたレイヤー`front_views_stage.usda`を開くので、撮る物のアセットだけを読みます。
- `compare_photo`（`render_view.py`）：写真と同じ視点で描きます。
- `nav_map(isaac=true)`（`nav_map.py`）：Isaac Simのコライダーでナビ地図を作ります（地図の各セルを、そこの床からの高さでPhysXの重なり判定で調べる）。`slam_eval(isaac=true)`も同じスクリプトで、LiDARの高さの薄い帯だけを取ります。
- `nav_map`は、ロボットを走らせるための出力も書きます（`nav_goals.py`。`isaac=true`でもbboxの地図から作ります）：ドアごとに敷地の中央を向いたスタート姿勢、ゾーンごとに一番開けた点のゴール、床の物ごとに正面の前（物の方を向き、正面から0.10 m）のドッキング姿勢、一番近いスタートから各ゴールへの最短経路です。`nav/goals.json`・`nav/goals.png`と、`nav/nav2/`のNav2のひな形（`launch.py`：この地図・機体の半径・最初のスタートをAMCLの初期姿勢にしてnav2_bringupを起動、`run_goals.py`：nav2_simple_commanderで`goals.yaml`の各ゴールへ走らせる）に書きます。`nav/places.json`（経路なしの名前付きの場所。名前は`^[a-z][a-z0-9_]*$`）と`nav/robot.json`（機体の大きさ）は他のツール向けです。`nav/`のJSONには整数の`format_version`が入ります。

  ![konbiniの作例のgoals.png：青い輪がドアのスタート、橙の輪がゾーンのゴール、紫の輪がドッキング姿勢、青い線が経路](images/nav_goals.png)

- `front_views.py`・`render_view.py`は、決まったコマ数だけ待ってから撮るのではありません。20コマおきに撮り直し、2枚続けて同じ画になったら止めます（`view.capture_settled`、上限900コマ）。シェーダーのコンパイル中に撮って、モデルが抜けることを防ぎます。

- `check_people.py`：`actors`を付けて作ったシーンの各`seat`へ人を1人ずつ歩かせて座らせ、うまくいかなかった数を数えます。
  - 席ごとに子プロセスで動かす（1プロセスで2席目を動かすとbehavior coreが落ちるため。`--together`なら全員を同時に）
  - 数える部分は`agentic_sim_world_gen.people_check`（純関数、Isaac不要）
    - 横滑り：体の向きに直交する速さが0.2 sの移動平均で0.25 m/s超
    - sitから着座までの間の横の跳び：1コマ0.15 m超（歩きの最大の段差は`walk_max_lateral_step`として出すだけ）
    - 動いた剛体の家具：1コマ0.1 mm超
  - 終了コードは、子の失敗・reportの欠落・errorの行があるときだけ1。座れなかった席があっても0なので、statusの列で見る
  - 子が`--child-timeout`（既定900秒）を超えて止まらないときは止めて、その席をエラー扱い（`error: timed out after N s`、終了コード124）にし、次の席へ進む。席の一覧を取る子にも同じ時間切れがある
  - 表の家具の2列（`furn_moved`・`furn_off[mm]`）は、動かせる剛体を1つも見られなかったとき`n/a`と出す（動かなかったという意味ではない）
  - `--together`では家具の数字は1回の実行の全体で1つなので、各行は`run`と出し、表の下に`furniture (whole run)`の1行で合計を出す
- `check_people.py`の既知の制限：Isaac Sim 6.1では、座る直前に人が横へ最大約0.11 m跳ぶ席があります。跳びの大きさは、sitの歩きが止まる点の横ずれで決まり、歩き始める位置・正面の点・隣の椅子を変えても変わりません。原因は確かめられておらず、シーンの側では避けられません。この動きを測るため、`--front-dist`（歩き先の正面の点までの距離。既定0.6 m）と`--full-track`（席ごとに全コマの位置と向き、hipsと正面の点も書く）があります。
どれもcheckと同じく、Isaac SimのPythonで動かします。

### 合成データ（SDG）

```mermaid
flowchart TD
    gen["generate_data"] --> sp["sdg.plan<br/>カメラ・照明・材質をシードから決める"]
    sp --> pj["sdg/plan.json"]
    pj --> rs["scripts/isaac/sdg.py<br/>Replicatorのwriter"]
    rs --> out["sdg/basic・coco・kitti<br/>summary.json・sheet.jpg"]
```

カメラ位置・照明・材質の割り当てはPython側（`sdg.plan`）がシードから決めて`sdg/plan.json`に書きます。Isaac側の`scripts/isaac/sdg.py`は、それを当ててReplicatorのwriterを回すだけです。ラベルはcomposeがprimに付けたUsdSemanticsを使います。生成した窓と自動ドアのガラスには、撮る前に`primvars:doNotCastShadows`を付けます（`sdg_glass.py`）。画像にはガラスが写ったまま、奥の物の箱・セグメンテーション・深度が取れます。窓やドアのアセットに含まれるガラスは対象外です。

`check_orbit`の回り込み画像：

![checkの回り込み](images/check_orbit.gif)

関係するファイル
- [scripts/isaac/check_scene.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/scripts/isaac/check_scene.py)
- [check_core.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/scripts/isaac/check_core.py)
- [view.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/scripts/isaac/view.py)
- [front_views.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/scripts/isaac/front_views.py)
- [nav_map.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/scripts/isaac/nav_map.py)
- [worker.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/scripts/isaac/worker.py)
- [src/agentic_sim_world_gen/service/isaac.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/service/isaac.py)：`check_in_isaac`・`live_exec`・`summarize_report`・`generate_data`
- [src/agentic_sim_world_gen/isaac_worker.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/isaac_worker.py)：`run`（起動したままのIsaac Simに仕事を渡す）
- [src/agentic_sim_world_gen/sdg.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/sdg.py)・[scripts/isaac/sdg.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/scripts/isaac/sdg.py)

## 8. 対話の流れ

```mermaid
sequenceDiagram
    actor U as ユーザー
    participant C as Claude（スキル）
    participant W as agentic-sim-world-gen<br/>MCP
    participant P as プレビュー

    U->>C: 6畳の書斎を作って
    C->>W: plan_questions
    W-->>C: 結果を大きく変える項目と既定<br/>（場所が分からないときだけ<br/>先に聞くask_now）
    C->>W: get_preferences
    C->>W: create_scene<br/>（用途・窓・プレビュー・<br/>叩き台の3Dまで）
    W->>P: preview.htmlを書いて開く<br/>（以後、保存のたびに更新）
```

```mermaid
sequenceDiagram
    actor U as ユーザー
    participant C as Claude（スキル）
    participant W as agentic-sim-world-gen<br/>MCP
    participant I as Isaac Sim

    W->>I: 物理なしで撮影<br/>（叩き台の3D）
    C->>W: view_candidates<br/>（怪しい物の候補を1枚の一覧で）<br/>/ select_asset
    C->>W: propose_layouts<br/>（並べ方に選択肢があるとき）
    C->>W: set_assumptions<br/>（配置から分からない推測だけ。<br/>残りはサーバーが記録）
    C->>W: 直したらfinish(draft=true)<br/>（叩き台を撮り直す）
    C->>U: 叩き台と推測を見せて<br/>「違う所を教えてください」
```

```mermaid
sequenceDiagram
    actor U as ユーザー
    participant C as Claude（スキル）
    participant W as agentic-sim-world-gen<br/>MCP
    participant P as プレビュー

    U->>P: ドラッグで移動・候補の差し替え・<br/>仮定に「違う」・メモ・雰囲気
    P->>W: POST api/edit（move / select /<br/>feedback / note / mood /<br/>choose_layout）
    U->>C: これでいい
    C->>W: get_scene（preview_edits・<br/>assumption_feedback・<br/>notesを読む）
```

```mermaid
sequenceDiagram
    actor U as ユーザー
    participant C as Claude（スキル）
    participant W as agentic-sim-world-gen<br/>MCP
    participant I as Isaac Sim

    C->>W: finish
    W->>I: USDを書いて<br/>物理settle＋撮影
    I-->>W: check.json・check.png・<br/>check_orbit
    W-->>C: check・指示との突き合わせ・<br/>ライセンス<br/>（問題があればstopped）
    C->>W: 問題があれば<br/>直して再finish
    C->>U: 指示との突き合わせ表・<br/>USD・ライセンスを報告
```

スキル（SKILL.md）がClaudeに指示している手順です。

1. **既定で叩き台**：`plan_questions`が場所ごとの質問表から、指示にまだ書かれていない項目と既定を返します。先には聞かず、既定で作って推測として記録します。
   先に聞くのは次の場合だけです。
   - 場所が分からないとき（`ask_now`）
   - 「先に質問して」と言われたとき（`ask_first`）
   - 後からの手直しが大きい2項目：用途がロボット（amr / manipulation）で機体の大きさが書かれていないとき、実在の場所（「うちの店」）の依頼で図面・写真が付いていないとき

   質問表が無い場所（病院・学校・駅など。`plan_questions`が`gallery`を返す）では、`show_gallery`が作例（`examples/`）と過去のシーンの上面図を並べたページ（`gallery.html`）を出し、選ばれた物のSceneSpecを`start_from_example`が叩き台にします。引き継いだ寸法・場所・仕上げ・什器は「作例「…」から」の推測として記録します（`gallery.py`）。
2. **作成**：`get_preferences`で前回までの好みを読み、`create_scene`を呼びます。`create_scene`は続けて用途の既定（`set_purpose`。密度・通路幅などを用途から決める、`scene/purpose.py`）と窓（`fill_windows`）まで進めます。
   仮定どうしが食い違えば（6畳に8人掛けの机、ロボットより狭い通路など。`scene/conflicts.py`）、叩き台を撮らずに`conflicts`を返します。Claudeはどちらを優先するかを1問だけ聞きます（おまかせなら広い方に合わせて報告）。
3. **候補の確認**：プレビューは`create_scene`が開きます。怪しい候補（代用・弱い一致・寸法や置き場所が合わない物）は`view_candidates`が1枚の一覧画像で返すので、見て差し替えます。
4. **配置**：issuesが0になるまで直し、使い勝手の注意を見ます。並べ方そのものが選択肢なら`propose_layouts`で2〜3案を出します。
5. **叩き台を見せる**：部屋の5項目と物ごとの仮定はサーバーが配置から記録します（`_auto_assumptions`）。そのため`set_assumptions`には、配置から分からない推測だけを書きます。
   3Dは`create_scene`が撮っています（直した後は`finish(draft=true)`で撮り直す）。推測したところを先に見せて止まります（「おまかせ」なら止まらない）。
6. **check**：合意したら`finish`（USD → check → 指示との突き合わせ → ライセンス）。
7. **突き合わせ**：`check_request`で指示の各項目を測ります。
8. **報告**：突き合わせ表・USDのパス・選んだアセット（代用を明記）・ライセンス。

### プレビューのページ

![プレビューのページ（上面図・checkの3D・候補の一覧）](images/gs_preview.jpg)

ユーザーはチャットだけでなく、プレビューのページでも操作できます。ページでの操作は、プレビューサーバーの`api/edit`からserviceの関数を呼んでシーンに反映されます。

| ページでの操作 | `api/edit`のop |
|---|---|
| layout.svgの物のドラッグ・回転 | `try`（動かしている途中の検査）・`move` |
| 候補カードのクリックでの差し替え | `select` |
| 「仮定」表の「違う」 | `feedback` |
| 配置案の「この案にする」 | `choose_layout` |
| 雰囲気の見本の選択・取り消し | `mood`・`mood_undo` |
| メモの書き込み・削除 | `note`・`note_delete` |
| 取り消し・削除・複製・密度・部屋・照明 | `restore`・`remove`・`duplicate`・`density`・`room`・`light` |

上面図やcheckの3Dをダブルクリックして書くメモ（「ここにライトを」）は、シーンを変えずに残ります（`notes.py`）。上面図では部屋の外接（±0.05 m）の外をダブルクリックしても欄を開かず、トーストで知らせます。Claudeが`resolve_notes`で返事をすると消えます。
次のターンのClaudeは、ツールの結果のstatusにある`preview_edits`・`assumption_feedback`・`notes`でページでの操作を知ります。

プレビューサーバーは、MCPサーバーのプロセスの中のスレッドです。
- 待ち受け：`127.0.0.1:8765`（`AGENTIC_SIM_WORLD_GEN_PREVIEW`）。使用中なら、そのフォルダで前に使った番号か、次の空き番号を使います。
- 配るもの：シーンの親フォルダ（ふつう`AGENTIC_SIM_WORLD_GEN_OUT`）の下。
- 更新：ページが1秒ごと（裏のタブでは5秒ごと）に`<scene>/api/version`で版を見て、変わったときだけページを取り直し、変わった部分だけを書き換えます。
- 書き込みの条件：ページに埋めたトークンと、loopbackからの接続。
- 読み出しの条件：Hostがloopbackの名前か待ち受けのアドレス（`0.0.0.0`で待ち受けるときはIPアドレス）。ドメイン名のHostは403です（DNS rebinding対策）。
- 文言の切り替え：起動元（`agentic-sim-world-gen preview`は`cli`、MCPは`mcp`。`server.set_launcher`）を`<meta name='wg-launcher'>`でページに渡し、「次のターンでClaudeが…」はMCPのときだけ、他は「保存しました。Claude(MCP)でこのシーンを開くと対応します」と出します（プロセス単位で、`preview.json`には残しません）。
- 404などのエラーページ：パスを出さない短い日本語のHTMLです。`/`はシーンの一覧で、ほかのフォルダの一覧は出しません。

ユーザーが直した値（`correction=true`の`set_room`・`set_layout`・`set_array`・`select_asset`、プレビューでの差し替え）は好みとして記録されます。2つ以上のシーンで同じ値（数値なら同じ向きの変化）になった項目は、次からの既定になります。

関係するファイル
- [.claude/skills/world-gen/SKILL.md](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/.claude/skills/world-gen/SKILL.md)：手順の全文
- [src/agentic_sim_world_gen/scene/questions.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/scene/questions.py)：`plan_questions`
- [src/agentic_sim_world_gen/scene/purpose.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/scene/purpose.py)：用途（demo / amr / manipulation / sdg）からの既定
- [src/agentic_sim_world_gen/scene/conflicts.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/scene/conflicts.py)：食い違う仮定の検出（床の占有・天井高・ロボットの通路幅・人数と席数）。statusの`conflicts`。あれば`create_scene`は叩き台を撮らない
- [src/agentic_sim_world_gen/gallery.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/gallery.py)：作例と過去のシーンの一覧（`entries`・`rank`）、ページ（`write_page`）、引き継いだ値（`inherited`）。作例の上面図は`scripts/make_gallery.py`で`data/gallery/`に作る
- [src/agentic_sim_world_gen/preferences.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/preferences.py)：`observe`・`apply`
- [src/agentic_sim_world_gen/preview/server.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/preview/server.py)：`serve`・`edit`（上の表のop）・`api/gallery/pick`（ギャラリーで選んだ作例）
- [src/agentic_sim_world_gen/notes.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/notes.py)：プレビューのメモの場所を言葉にする
- [src/agentic_sim_world_gen/preview/page.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/preview/page.py)・[changes.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/preview/changes.py)：ページと変更履歴

## 9. 写真から部屋を推定

流れは2段です。まず写真から部屋の寸法とカメラを推定し（`fit_photos`）、次にその結果をシーンに入れて、家具の位置を決めたり写真と見比べたりします。

### 部屋とカメラの推定

```mermaid
flowchart TD
    photos["写真"] --> lm["Claudeが目印を拾う<br/>部屋の角・壁の継ぎ目・開口の角"]
    photos -->|"depth.run"| dep["MoGe-2の深度<br/>stem.depth.npz"]
    lm --> fit["fit_photos<br/>photo_fit.fitの最小二乗"]
    dep -->|"depth=true"| fit
    fit --> res["部屋の寸法・開口・各カメラ"]
```

部屋を箱とみなし、写真ごとに見えている目印（部屋の角、壁と床の線、ドア・窓の角、複数の写真に写る共有点）の画素をClaudeが拾います。
`fit_photos`は、部屋の幅・奥行き・開口の位置・各カメラの位置と向き・視野角を未知数にして、目印の再投影の誤差を最小にします（純PythonのLevenberg–Marquardt）。
尺度は壁の高さで決まります。天井の目印が無ければ、カメラの高さ（`eye_height`）で決めます。
天井が見えないと写真ごとに尺度が別になるので、ドアの上端などの高さの分かる物は、それが写る写真の尺度しか決めません。幅・奥行きを測る写真（向かい合う2つの壁を写す写真）が高さの分かる物を写していなければ、その寸法はカメラの高さで決まったと結果の`scale`と警告に出します（`_scale_reach`）。
壁の高さも当てはめて、それが部屋の種類の範囲（`place`）から外れたり怪しい（`height_suspect`）ときは、同じ呼び出しの中で高さを固定して当て直し、目印が同じくらい合い、深度などメートルで測ったものも悪くならなければ固定した方を採ります（`height_refit`。placeが無い・載っていない部屋は当て直さない）。

単眼の深度（MoGe-2）を足すと、壁を1〜2面しか写さない写真でも寸法が決まりやすくなります。

### シーンに入れて確かめる

```mermaid
flowchart TD
    res["fit_photosの結果<br/>部屋の寸法・開口・各カメラ"] -->|"set_room / set_input"| scene["シーン"]
    res -->|"place_from_photos"| pp["photo_place.py<br/>足元の点から家具の位置・向き"]
    pp -->|"outlinesがあれば"| ref["photo_refine.py<br/>箱の投影を足元・矩形に合わせる"]
    pp --> scene
    ref --> scene
    scene -->|"compare_photo"| cmp["同じ視点で描いて写真と並べる"]
    scene -->|"measure_photo"| ms["photo_measure.py<br/>写真のカメラから見た部屋・通路の幅<br/>深度マップの床面と空き幅（depth_floor）"]
```

1. 結果は`set_room`と`set_input`（カメラ）でシーンに入れます。
2. 写真で家具の足元を拾っていれば、`place_from_photos`が、選んだアセットのfootprintをその点に当てはめて位置と向きを決めます。
   写真上で物を囲んだ矩形（`outlines`）も渡すと、アセットの箱を推定したカメラで写真に投影し、足元の画素と矩形に合うように位置を詰めます（`photo_refine.py`）。
3. `compare_photo`で同じ視点から描いて写真と見比べ、`measure_photo`で部屋と通路の幅を写真と数値で比べます。
   - 通路をまたぐ画素の組を`aisle_pair`で指すと、その幅が配置の目標（`SceneSpec.photo_aisle`）になります。使われるのは、配列の通路、`usability.photo_aisle`を通した歩行幅・広すぎの判定、statusの`photo_aisle`の比です。
   - 寸法の分かる物（棚1台・ドア・床タイルなど）が写っていれば、その画素を`known`で渡します。その物を物差しにした幅とカメラの高さも出します。

関係するファイル
- [src/agentic_sim_world_gen/photo_fit.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/photo_fit.py)：`fit`（結果の`scale`＝ 縮尺の根拠の一覧は`_scale_evidence`。高さの当て直しは`_height_refit`）・`FitRequest`・`PointObs`・`LineObs`・`SurfaceObs`
- [src/agentic_sim_world_gen/photo_refine.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/photo_refine.py)：`refine`（箱の投影と足元・輪郭の画素の差を最小化）
- [src/agentic_sim_world_gen/photo_place.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/photo_place.py)・[photo_measure.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/photo_measure.py)：写真から家具の位置、写真との幅の比較（幅には誤差の幅を付ける）
- [photo_vanish.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/photo_vanish.py)：写真の縦の線の消失点からカメラのピッチ・ロール
- [src/agentic_sim_world_gen/depth.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/depth.py)・[scripts/depth/moge_depth.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/scripts/depth/moge_depth.py)：単眼の深度
- [src/agentic_sim_world_gen/inputs.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/src/agentic_sim_world_gen/inputs.py)：入力の出典（`<stem>.source.json`）
- [scripts/isaac/render_view.py](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/scripts/isaac/render_view.py)：写真と同じ視点で描く
