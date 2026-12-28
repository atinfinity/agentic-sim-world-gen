# ロボットとパッケージ

[ROS 2 で使う](use-ros2.md)の一部。シーンにロボットを置き、ROS 2 のパッケージを書き出す。

このページの手順はファイルを書くだけで、Isaac Sim も ROS 2 も要らない(URDF の変換だけは別。下を参照)。

```bash
uv run agentic-sim-world-gen nav-map <scene>            # nav/map.pgm, map.yaml, places.json, robot.json
uv run agentic-sim-world-gen add-robot <scene>          # ros/robot.usda, ros/robot.json
uv run agentic-sim-world-gen ros2-pkg <scene>           # ros2_pkg/<name>/
```

- `nav-map`のロボットの半径は、シーンの用途に`robot_radius`があればそれ、無ければ 0.3 m(`--radius`で指定できる)。
- `add-robot`はロボットを`scene.usda`の上の別レイヤーに書く(シーン本体は変えない)。置く場所は`nav/places.json`の最初の出発点。`--place NAME`か`--pose=x,y,yaw_deg`で変えられる。もう一度実行すると上書きする。
- 置く前に位置を調べる。ロボットが壁・物・段差の縁・閉じた自動ドアに重なる位置や部屋の外は、何も書かずに断り、じゃまになっているものの id と、置ける場所の名前(`nav/places.json`から最大 5 個)を返す。最初の出発点は入口のドアのすぐ内側(`nav-map`の半径が小さいほどドアに近い)なので、大きいロボットは断られることが多い(同梱の例 22 個のうち、Nova Carter は`nav-map --radius 0.3`の地図で半分以上、`--radius 0.66`の地図で 3 個)。そのときは返された名前を`--place`に渡す。物は箱として見るので、テーブルの下も断る。`--force`を付けると warning を出して置く(物理で押し出されることがある)。ロボットはその場所の床の高さに立つ(段差の上や歩道の上、敷居の上、`collider`が`box`のラグの上も)。
- `--also=x,y,yaw_deg`で同じモデルのロボットをもう 1 台置く([2 台以上のロボットを同時に走らせる](use-ros2-experiments.md#2-台以上のロボットを同時に走らせる))。
- `--camera`で RGB-D カメラを足す(トピックは[こちら](use-ros2-launch.md#トピック))。
- `--model nova_carter`で、TurtleBot3 Burger の代わりに Isaac Sim の Nova Carter を置く。半径は 0.66 m(`base_link`から後ろの角まで)だが、置けるかの確認と Nav2 は、円でなく本体の四角(`footprint`、前 0.14 m・後ろ 0.607 m・左右 0.25 m)を使う。`nav-map`の半径が幅の半分(0.25 m)より小さいと warning が出る。`--radius 0.66`にすると、実際は通れる 0.9 m の開口も届かないと出る。Nav2 で確かめたのは、0.9 m の開口がある 2 部屋の往復だけ。家具の多い部屋は確かめていない。
- `ros2-pkg`は`<scene>/ros2_pkg/<name>/`に書く(毎回まるごと置き換える)。`--name`の既定はシーンのフォルダ名で、ROS 2 のパッケージ名に使える形に直す。`--maintainer "Name <email>"`で`package.xml`の maintainer を指定する(既定は仮の値)。`nav/`や`scene.usda`が今のシーンより古いと warning を出す(例: 編集のあと compose していない`scene.usda`。`compose`→`nav-map`→`ros2-pkg`の順でやり直す)。

パッケージの中身:

| ファイル | 内容 |
|---|---|
| `package.xml`、`CMakeLists.txt` | ament_cmake。データだけ |
| `launch/bringup.launch.py` | Isaac Sim・Nav2・rviz2 の起動([引数](use-ros2-launch.md)) |
| `launch/loopback_pose.py` | `loopback:=true`のとき、出発姿勢を渡す小さいノード(launch が起動する) |
| `maps/map.pgm`、`maps/map.yaml` | `nav/`の地図 |
| `params/nav2_params.yaml` | nav2_bringup(Jazzy)のパラメータに、ロボットの半径(あれば`footprint`)・フレーム・scan のトピック・初期位置を入れたもの。`default_server_timeout`は 20 ms でなく 200 ms(CPU が混んで返事が遅れても、目的地が失敗しないように) |
| `params/nav2_params_robot2.yaml` | 2 台目の Nav2 のパラメータ(`--also`のときだけ。3 台目からも同様) |
| `params/fastdds.xml` | `loopback:=true`のときだけ使う Fast DDS の設定 |
| `rviz/world.rviz` | 地図・TF・LaserScan・オドメトリ・Nav2 の経路・いまの目的地 |
| `isaac/ros_run.py` | Isaac Sim 側(`scripts/isaac/ros_run.py`のコピー) |
| `agentic_sim_world_gen.json` | パッケージの元になったシーン |

同じことは`agentic-sim-world-gen-mcp`の MCP ツール`nav_map`・`add_robot`・`ros2_package`でもできる。

## 自分のロボットを URDF から置く

`--urdf`で、自分の差動二輪のロボットを置く。`--model`は無視し、URDF のロボット名がモデル名になる。**Nav2 で走れるかは確かめていない。**

```bash
uv run agentic-sim-world-gen add-robot <scene> --urdf my_robot.urdf --robot-spec my_robot.json --pose=1,2,0
```

URDF は Isaac Sim 6.1 が変換するので、初回は Isaac Sim の Python(`ISAACSIM_PYTHON`か`ISAACSIM_PATH`)が要る。結果は`$AGENTIC_SIM_WORLD_GEN_CACHE/urdf/`(既定は`~/.cache/agentic-sim-world-gen/urdf/`)に残り、URDF・メッシュ・車輪の関節が同じ間は使い回す。変換したものは`<scene>/ros/urdf/<robot>/`にコピーし、`robot.usda`から相対パスで参照する。

`--robot-spec`は、URDF から分からないことを書いた JSON ファイル(MCP の`robot_spec`にはオブジェクトをそのまま渡してもよい)。

```json
{
  "radius": 0.2,
  "height": 0.3,
  "lidar": {"rays": 360, "range_min": 0.1, "range_max": 10.0, "hz": 5},
  "camera_mount": {"parent": "base_link", "xyz": [0.1, 0.0, 0.2]},
  "frictionless": ["caster"],
  "drive": {"left_joint": "left_wheel_joint", "right_joint": "right_wheel_joint"}
}
```

| キー | 要るとき |
|---|---|
| `radius`、`height` | いつも [m] |
| `footprint` | 任意。前後に長いロボットなど、円だと大きすぎるとき。`base_link`から見た多角形の頂点`[[x, y], ...]`(3 点以上、[m]、x が前)。`base_link`の原点を含み、`radius`の円に収まること |
| `lidar` | いつも。`rays`(整数)・`range_min`・`range_max`・`hz`。`intensity`は任意(既定 200)。`z`も任意(LiDAR の床からの高さ [m]。書かなければ変換した USD から読む) |
| `max_speed` | 任意。ロボットの前後の最高速度 [m/s]。Nav2 のパラメータの最高速度をこの値まで下げる(元の値の前 0.5 m/s・後ろ 0.35 m/s より速くはしない) |
| `drive` | 同じ親リンクの`continuous`関節がちょうど 2 本でないとき`left_joint`と`right_joint`。URDF から読めないとき`wheel_separation`と`wheel_radius`(半径は円柱の collision から読む) |
| `frames` | URDF に`base_link`が無い、またはよくある名前(`base_scan`・`lidar`・`laser`など)のスキャン用リンクが無いとき、`base_link`と`base_scan`(リンク名) |
| `camera_mount` | `--camera`を付けるとき。`parent`のリンクと、その上の`xyz` |
| `frame_prims` | 任意。変換した USD の中で、フレームの prim の名前がリンク名と違うとき、`{"<frame>": "<prim>"}`(prim の名前、またはロボットのルートからの相対パス) |
| `topics` | 任意。`scan`・`odom`・`cmd_vel`などのトピック名 |
| `odom_hz` | 任意。`/odom`と`/tf`の頻度(既定 30) |
| `frictionless` | キャスターなど、滑らせるリンク |
| `packages` | `package://<name>/`のメッシュがあり、URDF より上に同じ名前のフォルダが無いとき、`{"<name>": "<folder>"}` |

足りないもの、型・値の違うもの(`wheel_radius`が 0 など)、知らないキー(書き間違い)があると何も書かず、そのキーと、選ぶための関節とリンクの一覧を返す。

駆動輪の`<axis>`は、2 本とも`base_link`のフレームで見て左(`0 1 0`)を向いている必要がある。右向きだと、前進の指令でその車輪が逆に回るので断る。

置く位置と`/odom`・`/scan`の基準は`base_link`。ルートリンクが別(`base_footprint`など)で、`base_link`がそこからずれたり向きが違ったりしてもよい。傾いている`base_link`は断る。

車輪の下端がルートリンクより低い URDF(`base_link`が車軸の高さにあるなど)は、その分だけ高く置くので、車輪は床の上から始まる。見るのは駆動輪だけで、駆動輪より低いキャスターは床に入って始まる。

指令より小さくしか旋回しないときは、`wheel_separation`に車輪の外側の縁の間隔を書く。幅のある円柱は、関節の位置ではなく外側の縁で床に接する。

## ロボットの動きの限界

- 遅い旋回は指令より小さく回る。PhysX の計算の反復が足りず、車輪が目標の速さに届かないため。`ros_run.py`は反復を既定の 32 回から 64 回に増やしているが、それでも 0.1 / 0.2 / 0.5 rad/s の指令に対して、回るのは Nova Carter で 56 / 93 / 96 %、TurtleBot3 で 32 / 53 / 73 %(Isaac Sim 6.1)。向きを細かく合わせる実験や、所要時間の絶対値を見る実験には向かない。
- 指令が 0 の間は、車輪の目標速度を書き直さない。書き続けると、止まっているロボットが計算の誤差で少しずつ動くため。凸凹の上などで揺れている間は、わずかに動くことがある。
- 床と地面の当たり判定は、辺が 5 m 以下の三角メッシュにしてある。三角メッシュには厚みが無いので、落ちてきた小さい物がすり抜けないように`contactOffset`を 0.2 m にしてある。こうなる前に compose したシーンでは、長さが床の厚さの約 100 倍を超える部屋(既定の 0.12 m なら約 12 m)で、TurtleBot3 が傾いて走れなかった。`compose`をやり直すと直る。
- `footprint`のあるロボットでも、`nav-map`の届く範囲と Nav2 の経路計画は円で考える。経路計画が使う円は`base_link`から一番近い辺まで(Nova Carter は 0.14 m)なので、本体より狭いすき間に経路を引くことがあり、そこは制御側が多角形で判定して止まる。その場で向きを変えるには`radius`の広さが要る。
- `isaac/ros_run.py`と Nav2 のパラメータはパッケージの中のコピーなので、古いパッケージは`add-robot`と`ros2-pkg`をやり直す。

- Nav2 の最高速度は、TurtleBot3 Burger では実機と同じ 0.22 m/s、URDF のロボットでは`--robot-spec`の`max_speed`、ほかは前 0.5・後ろ 0.35 m/s。別の上限にするには、`ros/robot.json`に`"max_speed": 0.15`のように足して`ros2-pkg`をやり直す(`add-robot`をやり直すと消える。建物では、ロボットを置いた階の`ros/robot.json`に足して`building`からやり直す)。0.5 m/s より速くはならない。
