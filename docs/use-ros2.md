# ROS 2 で使う

プレビュー(試験的)

できあがったシーンにロボット(TurtleBot3 Burger・Nova Carter・自分の URDF)を置き、ROS 2 Jazzy のパッケージ(launch・地図・Nav2 のパラメータ・rviz の設定)を書き出して、Isaac Sim の中で Nav2 で走らせる。
ROS 2 側の MCP サーバーが、そのパッケージの起動、トピックの確認、シーンの場所を目的地にした Nav2 の評価を行う。Nav2 だけを[シミュレーター無しで](#シミュレーター無しで-nav2-を動かす)動かすこともできる。

必要なもの:

- agentic-sim-world-gen で作り、compose 済みのシーン(`scene.usda`)
- pip で入れた Isaac Sim 6.1(ROS 2 Jazzy のブリッジのライブラリが同梱されている)。`loopback:=true`だけなら要らない
- `nav2_bringup`と`rviz2`の入った ROS 2 Jazzy(Ubuntu 24.04)。同じマシンでもコンテナでもよい

## 1. ロボットとパッケージ

ここまではファイルを書くだけで、Isaac Sim も ROS 2 も要らない(URDF の変換だけは別。下を参照)。

```bash
uv run agentic-sim-world-gen nav-map <scene>            # nav/map.pgm, map.yaml, places.json, robot.json
uv run agentic-sim-world-gen add-robot <scene>          # ros/robot.usda, ros/robot.json
uv run agentic-sim-world-gen ros2-pkg <scene>           # ros2_pkg/<name>/
```

- `nav-map`のロボットの半径は、シーンの用途に`robot_radius`があればそれ、無ければ 0.3 m(`--radius`で指定できる)。
- `add-robot`はロボットを`scene.usda`の上の別レイヤーに書く(シーン本体は変えない)。置く場所は`nav/places.json`の最初の出発点。`--place NAME`か`--pose=x,y,yaw_deg`で変えられる。もう一度実行すると上書きする。
- 置く前に位置を調べる。ロボットが壁・物・段差の縁・閉じた自動ドアに重なる位置や部屋の外は、何も書かずに断り、じゃまになっているものの id と、置ける場所の名前(`nav/places.json`から最大 5 個)を返す。最初の出発点は入口のドアのすぐ内側(`nav-map`の半径が小さいほどドアに近い)なので、大きいロボットは断られることが多い(同梱の例 22 個のうち、Nova Carter は`nav-map --radius 0.3`の地図で半分以上、`--radius 0.66`の地図で 3 個)。そのときは返された名前を`--place`に渡す。物は箱として見るので、テーブルの下も断る。`--force`を付けると warning を出して置く(物理で押し出されることがある)。ロボットはその場所の床の高さに立つ(段差の上や歩道の上、敷居の上、`collider`が`box`のラグの上も)。
- `--camera`で RGB-D カメラを足す(トピックは[下](#トピック))。
- `--model nova_carter`で、TurtleBot3 Burger の代わりに Isaac Sim の Nova Carter を置く。半径は 0.66 m(`base_link`から後ろの角まで)だが、置けるかの確認と Nav2 は、円でなく本体の四角(`footprint`、前 0.14 m・後ろ 0.607 m・左右 0.25 m)を使う。`nav-map`の半径が幅の半分(0.25 m)より小さいと warning が出る。`--radius 0.66`にすると、実際は通れる 0.9 m の開口も届かないと出る。Nav2 で確かめたのは、0.9 m の開口がある 2 部屋の往復だけ。家具の多い部屋は確かめていない。
- `ros2-pkg`は`<scene>/ros2_pkg/<name>/`に書く(毎回まるごと置き換える)。`--name`の既定はシーンのフォルダ名で、ROS 2 のパッケージ名に使える形に直す。`--maintainer "Name <email>"`で`package.xml`の maintainer を指定する(既定は仮の値)。`nav/`や`scene.usda`が今のシーンより古いと warning を出す(例: 編集のあと compose していない`scene.usda`。`compose`→`nav-map`→`ros2-pkg`の順でやり直す)。

パッケージの中身:

| ファイル | 内容 |
|---|---|
| `package.xml`、`CMakeLists.txt` | ament_cmake。データだけ |
| `launch/bringup.launch.py` | Isaac Sim・Nav2・rviz2 の起動(引数は下) |
| `launch/loopback_pose.py` | `loopback:=true`のとき、出発姿勢を渡す小さいノード(launch が起動する) |
| `maps/map.pgm`、`maps/map.yaml` | `nav/`の地図 |
| `params/nav2_params.yaml` | nav2_bringup(Jazzy)のパラメータに、ロボットの半径(あれば`footprint`)・フレーム・scan のトピック・初期位置を入れたもの。`default_server_timeout`は 20 ms でなく 200 ms(CPU が混んで返事が遅れても、目的地が失敗しないように) |
| `params/fastdds.xml` | `loopback:=true`のときだけ使う Fast DDS の設定 |
| `rviz/world.rviz` | 地図・TF・LaserScan・オドメトリ・Nav2 の経路・いまの目的地 |
| `isaac/ros_run.py` | Isaac Sim 側(`scripts/isaac/ros_run.py`のコピー) |
| `agentic_sim_world_gen.json` | パッケージの元になったシーン |

同じことは`agentic-sim-world-gen-mcp`の MCP ツール`nav_map`・`add_robot`・`ros2_package`でもできる。

### 自分のロボットを URDF から置く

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

## 2. ビルドと起動

```bash
source /opt/ros/jazzy/setup.bash
colcon build --base-paths <scene>/ros2_pkg
source install/setup.bash
ros2 launch <name> bringup.launch.py isaac_python:=<isaac venv>/bin/python rviz:=true
```

| 引数 | 既定 | 内容 |
|---|---|---|
| `sim` | `true` | Isaac Sim を起動する(`<scene_dir>/ros/robot.usda`を`isaac/ros_run.py`で開く) |
| `nav2` | `true` | Nav2 と AMCL。`false`なら出発点で`map`→`odom`の static TF を出す |
| `loopback` | `false` | [シミュレーター無しで](#シミュレーター無しで-nav2-を動かす) Nav2 を動かす。`sim`は無視する |
| `slam` | `false` | AMCL(`nav2:=false`なら static TF)の代わりに slam_toolbox で[地図を作る](#slam-の地図を作って採点する)。`loopback:=true`とは一緒に使えない |
| `rviz` | `false` | rviz2 を起動する |
| `isaac_python` | なし | pip パッケージ`isaacsim`の入った venv の python。`sim:=true`では必須で、省くと理由を出して launch を終える |
| `scene_dir` | パッケージを作ったときのシーンのパス | シーンのフォルダ |
| `optics` | `false` | `true`で、`/scan`がガラスを通り抜け、鏡で反射する。`sim:=true`のときだけ効く(下の「ガラスと鏡を LiDAR が見誤る場合を試す」) |
| `glass_seen_deg` | `0` | `optics:=true`のとき、法線からこの角度 [°] 以内で当たる光線にはガラスが見える |
| `seconds` | `0` | Isaac Sim を動かす秒数(0 は止めるまで)。Isaac Sim が終わると(時間切れでも、落ちても)launch ごと終わる |
| `hang_seconds` | `300` | Isaac Sim の 1 回の更新がこの秒数を超えたら終わる(0 で見ない)。[物理が止まったとき](#物理が止まったとき)を参照 |

`sim:=true`では、Isaac Sim を環境を作り直して起動する。`ROS_DISTRO`・`AMENT_PREFIX_PATH`・`PYTHONPATH`は渡さず、`LD_LIBRARY_PATH`は同梱の Jazzy のライブラリ、`RMW_IMPLEMENTATION=rmw_fastrtps_cpp`、`FASTDDS_BUILTIN_TRANSPORTS=UDPv4`にする。`ROS_DOMAIN_ID`は引き継ぐ。
ROS 2 側にも`FASTDDS_BUILTIN_TRANSPORTS=UDPv4`を付け、`ROS_DOMAIN_ID`はネットワーク上のほかの ROS 2 と重ならない番号にする。

初回はシェーダーのコンパイルがあり、トピックが出るまで数分かかる。

### 物理が止まったとき

PhysX はエラーのあとに止まることがあり、Isaac Sim 自体は動き続けるので、そのままではトピックがずっと黙る。`ros_run.py`はこれに気付いて終了コード 3 で終わり、launch も終わる。理由は画面と結果の JSON の`error`に、PhysX のエラーはその前のログに出る。終わるのは次のどちらか。

- 更新は続くのに、sim 時間が 300 回を超える更新かつ 5 秒を超えて進まない。タイムラインの一時停止は数えず、停止は数える。最初の更新でもう止まっていたら、すぐに終わる。
- 1 回の更新が`hang_seconds`を超えて戻らない。最初の更新はシェーダーのコンパイルで数分かかることがあるので、短くしすぎない。再生を始める前のステージの読み込みは見ていない。

前者は椅子 4 脚、後者は 8 脚を重ねて置いたときに起きた。重なっている物は離す。

### シミュレーター無しで Nav2 を動かす

```bash
sudo apt install ros-jazzy-nav2-loopback-sim    # rosdep でも入る
ros2 launch <name> bringup.launch.py loopback:=true
```

Nav2 に付属する nav2_loopback_sim が、`cmd_vel`のとおりにロボットを動かし、`/scan`を地図から作る。GPU も Isaac Sim も要らない。目的地・Behavior Tree・シナリオの筋書きを速く試すためのもの。

- 物理も自己位置の誤差も無い。壁にぶつかっても止まらず、すべりも段差も無い。実際に走れるか、LiDAR や AMCL の良し悪しは、Isaac Sim で確かめる。
- `/scan`は base フレームで出る。地図に無い物は見えない。カメラは無い。
- `sim`は無視する(`isaac_python`は要らない)。
- rviz2 以外の全ノードを実時間で動かす(`use_sim_time`は false)。シミュレーターが出す`/clock`も実時間なので、`use_sim_time:=true`の自作ノードもそのまま使える。
- 出発姿勢は、パッケージを作ったときの`ros/robot.json`の pose。`/initialpose`を送ると、その場所へ移る。
- `map_server`や`loopback_simulator`が落ちると、理由を出して全体が終わる。`ros2 launch`の終了コードはそのときも 0 なので、スクリプトからは目的地に着いたかで判断する。止めるときは SIGINT(Ctrl-C)を送る。SIGTERM だとノードが残る。
- Fast DDS の設定`params/fastdds.xml`を環境変数`FASTRTPS_DEFAULT_PROFILES_FILE`で渡す。送信バッファが足りなくなったら増やす設定で、これが無いと、CPU が混んでいるとき Nav2 が起動中に止まったままになることがある。この変数を自分で設定しているときは上書きしない(作業フォルダの`DEFAULT_FASTRTPS_PROFILES.xml`も優先される)。そのときは、自分のプロファイルに`send_buffers`の`dynamic`を足す。

3 つのワールドで名前の場所まで走らせ、結果を JUnit 形式の`test.xml`に残すことを 1 コマンドで行う例(scenario_execution の OpenSCENARIO 2)が [ros2/examples/scenario_execution](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/ros2/examples/scenario_execution/README.md)(英語)にある。同じフォルダに、Isaac Sim で自動ドアをロボットの目の前で閉め、また開ける例もある。

### トピック

| トピック | 内容 |
|---|---|
| `/clock` | シミュレーションの時刻 |
| `/odom`、`/tf` | 30 Hz。`odom`→`base_link` |
| `/tf_static` | `base_link`→`base_scan` |
| `/scan` | 5 Hz、360 本、0.16〜8.0 m(LDS-02 相当)。コリジョンへのレイキャスト |
| `/cmd_vel` | 入力(Twist)。次の指令が来るまで最後の指令を続ける |

これは TurtleBot3 Burger の値。Nova Carter のスキャンは 10 Hz、0.05〜30 m、フレームは`front_2d_lidar`。URDF のロボットは spec の`lidar`の値になる。レイはロボットのヨーだけに従うので、本体が傾いても床をスキャンしない。

`add-robot --camera`のときはさらに次が出る。

| トピック | 内容 |
|---|---|
| `/camera/image_raw` | 5 Hz、`rgb8`、640x480、水平画角 69° |
| `/camera/depth/image_raw` | 5 Hz、`32FC1`、光軸方向の距離 [m]、0.01〜50 m |
| `/camera/camera_info`、`/camera/depth/camera_info` | 画像と同じ時刻。歪み無し |
| `/tf_static` | `base_link`→`camera_link`→`camera_optical_frame`も足す |

周期はシミュレーションの時刻で数える。画像の時刻は、写っている描画の時刻(既定の`--render-hz 30`では、最新の`/clock`の 1/15 秒前)。

launch を使わずに Isaac Sim を動かすとき(例: Isaac はホスト、ROS 2 はコンテナ)は、同じ環境で`ros_run.py`を起動し、launch は`sim:=false`にする。

```bash
J=<isaac venv>/lib/python3.12/site-packages/isaacsim/exts/isaacsim.ros2.core/jazzy/lib
env OMNI_KIT_ACCEPT_EULA=YES RMW_IMPLEMENTATION=rmw_fastrtps_cpp LD_LIBRARY_PATH=$J \
    ROS_DOMAIN_ID=45 FASTDDS_BUILTIN_TRANSPORTS=UDPv4 \
    <isaac venv>/bin/python scripts/isaac/ros_run.py <scene>/ros/robot.usda --seconds 0
```

`agentic-sim-world-gen-mcp`の MCP ツール`sim_start`・`sim_status`・`sim_stop`も、同じことを裏で行う。`sim:=true`と同時には使わない(Isaac Sim が 2 つになる)。

### ロボットの動きの限界

- 遅い旋回は指令より小さく回る。PhysX の計算の反復が足りず、車輪が目標の速さに届かないため。`ros_run.py`は反復を既定の 32 回から 64 回に増やしているが、それでも 0.1 / 0.2 / 0.5 rad/s の指令に対して、回るのは Nova Carter で 56 / 93 / 96 %、TurtleBot3 で 32 / 53 / 73 %(Isaac Sim 6.1)。向きを細かく合わせる実験や、所要時間の絶対値を見る実験には向かない。
- 指令が 0 の間は、車輪の目標速度を書き直さない。書き続けると、止まっているロボットが計算の誤差で少しずつ動くため。凸凹の上などで揺れている間は、わずかに動くことがある。
- 床と地面の当たり判定は、辺が 5 m 以下の三角メッシュにしてある。三角メッシュには厚みが無いので、落ちてきた小さい物がすり抜けないように`contactOffset`を 0.2 m にしてある。こうなる前に compose したシーンでは、長さが床の厚さの約 100 倍を超える部屋(既定の 0.12 m なら約 12 m)で、TurtleBot3 が傾いて走れなかった。`compose`をやり直すと直る。
- `footprint`のあるロボットでも、`nav-map`の届く範囲と Nav2 の経路計画は円で考える。経路計画が使う円は`base_link`から一番近い辺まで(Nova Carter は 0.14 m)なので、本体より狭いすき間に経路を引くことがあり、そこは制御側が多角形で判定して止まる。その場で向きを変えるには`radius`の広さが要る。
- `isaac/ros_run.py`と Nav2 のパラメータはパッケージの中のコピーなので、古いパッケージは`add-robot`と`ros2-pkg`をやり直す。

- Nav2 の最高速度は、TurtleBot3 Burger では実機と同じ 0.22 m/s、URDF のロボットでは`--robot-spec`の`max_speed`、ほかは前 0.5・後ろ 0.35 m/s。別の上限にするには、`ros/robot.json`に`"max_speed": 0.15`のように足して`ros2-pkg`をやり直す(`add-robot`をやり直すと消える。建物では、ロボットを置いた階の`ros/robot.json`に足して`building`からやり直す)。0.5 m/s より速くはならない。

### 自動ドア

シーンに自動ドア(`style: "auto_sliding"`の開口)があると、Isaac Sim がドアごとに次を出す。`<id>`はドアの prim 名で、開口の id の記号を`_`に替えたもの(`entry-1`なら`entry_1`)。開口の id は英字で始まる ASCII にする。それ以外は名前が`_`で始まり、`ros2 service list`に出なくなる。

| 名前 | 型 | 内容 |
|---|---|---|
| `/doors/<id>/open` | サービス`std_srvs/srv/SetBool` | `true`で開けたまま、`false`で閉めたままにする。センサーの前に何があっても変わらない |
| `/doors/<id>/auto` | サービス`std_srvs/srv/Trigger` | センサーで開く動き(起動したときの状態)に戻す |
| `/doors/<id>/position` | トピック`std_msgs/msg/Float32` | シミュレーションの時刻で 10 Hz。0 が全閉、1 が全開。2 枚のうち開きの小さいほう |

```bash
ros2 service list | grep doors
ros2 service call /doors/entry_1/open std_srvs/srv/SetBool "{data: true}"
ros2 topic echo /doors/entry_1/position
ros2 service call /doors/entry_1/auto std_srvs/srv/Trigger
```

- サービスは指示を受けたところで返る。ドアが動き終わるまでシミュレーションの時刻で約 1 秒かかる(幅 1.5 m のドア)ので、`position`を見て待つ。
- `false`は挟み込みを見ない。ドアの間にロボットがいても、閉まろうとして押す。
- この機能より前に作ったパッケージには入っていない。`ros2-pkg`を実行し直す。

### エレベーターで別の階へ行く

できあがったシーンを階として積み、エレベーターでつなぐ。Nav2 で走るロボットが、かごを呼んで乗り、別の階の場所まで行ける。例は`examples/two_floors/`。

1. 階ごとに 1 つのシーンを作る。外に面した壁に、どの階でも同じ位置・同じ大きさのエレベーターの扉を置く(`id`も同じにする)。

   ```json
   {"id": "lift", "kind": "door", "wall": "east", "offset": 2.5, "width": 0.9, "height": 2.1, "style": "elevator", "car": [1.4, 1.4]}
   ```

   `car`はかごの内側の幅と奥行き。かごは壁の外側に付くので、その場所をほかの階の部屋がふさいでいるとエラーになる。
2. 階の並びを`building.json`に、下の階から書く。`height`(その階の床から次の階の床まで)は、省くと部屋の高さから決まる。

   ```json
   {"name": "two_floors", "start": "F1", "floors": [{"name": "F1", "scene": "f1"}, {"name": "F2", "scene": "f2"}]}
   ```

3. 全部の階を`compose`・`nav-map`し、始める階(`start`)にロボットを置いて、`building`を実行する。

   ```bash
   cp -r examples/two_floors out/two_floors
   for f in f1 f2; do
     uv run agentic-sim-world-gen resolve out/two_floors/$f.json -o out/two_floors/$f
     uv run agentic-sim-world-gen compose out/two_floors/$f
     uv run agentic-sim-world-gen nav-map out/two_floors/$f
   done
   uv run agentic-sim-world-gen add-robot out/two_floors/f1 --pose=1.5,1.5,0
   uv run agentic-sim-world-gen building out/two_floors
   ```

   `building.usda`、`ros/`、`ros2_pkg/two_floors/`(階ごとの地図と`go_to_floor.py`)ができる。階のシーンを直したら`building`もやり直す。MCP では`make_building`。
4. `colcon build`して起動し、行き先を階と場所で指定する。

   ```bash
   ros2 launch two_floors bringup.launch.py isaac_python:=<isaac venv>/bin/python
   ros2 run two_floors go_to_floor.py F2 --place dock_shelf      # nav/places.json の場所
   ros2 run two_floors go_to_floor.py F1 --pose 1.5 1.5 180      # x y yaw_deg
   ```

   `ros-jazzy-nav2-simple-commander`が要る(`rosdep install`で入る)。

`go_to_floor.py`は、扉の前へ走る → かごを呼ぶ → 乗る → 行き先の階を指示する → 着いたら地図を切り替える → 目的地へ走る、の順に動く。着いたら終了コードは 0。

自分のプログラムから動かすときは次を使う。

| 名前 | 型 | 内容 |
|---|---|---|
| `/elevators/<id>/<階>/call` | サービス`std_srvs/Trigger` | その階へかごを呼ぶ。乗ってから呼べば行き先の指示になる。移動中に別の階を呼ぶと断られる(`success: false`) |
| `/elevators/<id>/status` | トピック`std_msgs/String`(JSON) | sim 時間で 10 Hz。`floor`・`target`・`phase`(`idle`・`opening`・`open`・`closing`・`moving`)・`door`(0〜1)・`robot_floor`・`robot_in_car` |

- 扉は、次に別の階へ呼ばれるまで開いたまま。出入口に何かある間は閉まらない。
- 地図の座標は全部の階で共通なので、階を移っても自己位置は変わらない。切り替えるのは地図(`/map_server/load_map`)だけで、`/initialpose`は送らない。
- `nav2_simple_commander`の`waitUntilNav2Active()`をそのまま呼ぶと、初期姿勢 (0, 0, 0) を何度も送って自己位置が壊れる。`localizer="map_server"`を渡す。
- 自動ドアの名前には階が付く(`/doors/F1_entry_1/open`)。
- `/reset_pose`はかごを動かさない。始める階にかごがあるときに使う。
- 階の立ち入り禁止と速度制限のマスクは、建物のパッケージには入らない。
- 敷居は部屋の床・かごの床と同じ高さ。区画ごとの床(`Zone.floor`。玄関など名前から自動で決まる床も含む)や床のエリア(`floor_areas`)がある部屋では、扉の下に 1 mm 以上の段差が残る。TurtleBot3 はこの段差で前へ傾くことがある。

### 立ち入り禁止と速度制限

ロボットに入ってほしくない区域や、速度を落とさせたい区域がシーンにあると、`nav-map`が Nav2 の costmap filter 用のマスクを`nav/`に書き、`ros2-pkg`が起動に組み込む。どちらも無いシーンでは何も変わらない。

- 立ち入り禁止(keepout): 屋外の部屋の`areas`のうち、物を置かない区域(`road`・`water`と、`keep_clear: true`のもの)。`crosswalk`は除く(歩道どうしを渡れるように)。
- 速度制限: 間取りの`zones`か屋外の`areas`に`speed_limit`(m/s、0 より大きく 1.0 以下)を書く。重なる所は小さいほう。ロボットの最高速度(TurtleBot3 Burger は 0.22 m/s、Nova Carter は 0.5 m/s)より大きい値は書かない(`ros2-pkg`が warning を出す)。0.1 以上にする(Nav2 の設定は 10 秒で 0.5 m 進まないと止まったとみなすので、0.05 m/s 以下では走りきれない)。
- 室内の部屋の地図は壁までなので、部屋の外(`site`)の区域は使わない。

| ファイル | 内容 |
|---|---|
| `nav/keepout_mask.pgm`、`.yaml` | 地図と同じ大きさ・原点・解像度。禁止区域は 0、ほかは 254 |
| `nav/speed_mask.pgm`、`.yaml` | `mode: raw`。値は速度制限の 100 倍(0.1 m/s なら 10)、制限なしは 0 |

- `nav2:=true`のとき、launch がマスクごとに`map_server`と`costmap_filter_info_server`を起動する。
- 禁止区域は costmap で壁と同じように膨らむので、経路は区域の縁から離れて通る。いまの速度制限は`/speed_limit`に出る。
- 出発点や目的地が禁止区域の中にあると、`nav-map`が warning を出す。Nav2 はそこへ行かない。
- シーンの区域を変えたら`nav-map`と`ros2-pkg`をやり直し、ビルドし直す。

### Gazebo のワールド

`nav_map`(`agentic-sim-world-gen nav-map`)は、地図と同じ材料から Gazebo(Harmonic、SDFormat 1.11)のワールド`nav/world.sdf`も書く。GPU の無いマシンで Nav2 を試すためのもの。Isaac Sim も`compose`も要らない。

```bash
uv run agentic-sim-world-gen nav-map <scene> --radius 0.22 --height 0.5
gz sim <scene>/nav/world.sdf
```

- 入るもの: 壁(ドアと窓は穴)、柱、階段(1 段ずつ)、手すり(棒と柱)、段差のある床、エレベーターのかご、屋外の建物と縁石、物 1 つにつき外接箱 1 つ。どれも動かない。ほかに地面と光。
- 座標は`map.yaml`の`map`と同じ。ロボットは`nav/places.json`の`x`・`y`・`yaw_deg`に出し、高さはその場所の床の高さ`z`に 1 cm ほど足す(`z`は、段差のある床や歩道の上では 0 でない)。
- 室内の部屋に`site`があるときは、外に置いた物(自動販売機など)だけが入り、歩道・縁石・隣の建物は入らない。地図は壁までなので、ロボットは室内だけで使う。
- 入らないもの: 地図と同じく、ラグ、カーテン、ドアの板(開いた扱い)、天井の物、`--min-height`より低い物、2 cm 以下の段差。棚の上の商品も入らない。
- 地図と違うところ: ロボットより高い物(壁の棚、ドアの上の壁)も実際の高さで入る。水(池など)は地図では塗るが、ワールドには何も無い。避けさせるには keepout マスクを使う。`isaac=true`の地図(collider から作る方)とは、机の下などが合わない。
- ロボットは入っていない。`gpu_lidar`と IMU の計算に要るプラグインは入れてあるので、ロボットのモデルを足して`ros_gz_bridge`でつなぐ。`ros2-pkg`の launch は Gazebo を起動しない。
- 物を動かしたら`nav-map`をやり直す(地図と一緒に書き直される)。`agentic-sim-world-gen variants`は、元のシーンに`nav/`があれば、バリエーションごとに同じロボットの大きさで`nav/`(地図・goals・`world.sdf`)を作る。`isaac=true`の地図は作らない。作れなかったものは`nav_error`と warning に出て、残りは続ける。

Nav2 で走らせた結果(2026-12、Gazebo 8.15、GPU なしのコンテナ、TurtleBot3 Waffle、nav2_bringup、`examples/`の restaurant・outdoor_yard・small_restaurant):

- **地図との一致**: 自己位置に真値を使い、目的地を 5 か所ずつ回らせて、15 か所すべてに着いた。着いた所の LiDAR の点は、室内の 2 つでは全部が地図の占有セルから 0.1 m 以内。屋外では 86〜100 %で、LiDAR が 12 m 以上先の地面を拾うことがある。
- **AMCL の設定**: nav2_bringup の標準の`alpha1`〜`alpha5`(0.2)では、自己位置が数 m ずれて着けないことがある。同じ 4 か所を各 1 回回らせると、0.2 では restaurant 3/4・outdoor_yard 1/4、0.05 ではどちらも 4/4 着いた。`ros2-pkg`が作る`params/nav2_params.yaml`は 0.05 なので、これを使う。
- **実時間比**: Core i7-9800X で 1.0(Gazebo の既定の上限)。上限を外すと(`<world>`の中に`<physics type="ode"><max_step_size>0.001</max_step_size><real_time_factor>0</real_time_factor></physics>`を足す)、走行中は restaurant 1.7、outdoor_yard 2.4、small_restaurant 2.4。

### Open-RMF の地図にする

場所・通路・壁・自動ドア・エレベーターを、Open-RMF の建物地図(`<名前>.building.yaml`)に書き出す。`rmf_building_map_tools`がそのまま読む。

```bash
uv run agentic-sim-world-gen rmf-map <scene>          # 先に nav-map。<scene>/nav/<名前>.building.yaml と rmf_map.png
uv run agentic-sim-world-gen rmf-map out/two_floors   # building.json のフォルダー。先に各階のシーンで nav-map。階がレベル、エレベーターが lift になる
ros2 run rmf_building_map_tools building_map_generator nav <名前>.building.yaml nav_graphs   # nav_graphs/0.yaml が経路グラフ
```

| Open-RMF | 元 |
|---|---|
| level | シーン 1 つなら`L1`。建物なら`building.json`の階の名前と床の高さ |
| 名前付きの頂点 | `nav/places.json`の場所。建物では階の名前が前に付く(`F1_dock_shelf`) |
| lane(双方向、`graph_idx` 0) | ロボットの中心が通れるマスの中だけを通る。`nav-map`のロボットの大きさを使う |
| wall | 壁の中心線。ドアと開口で切る |
| door(`double_sliding`) | 自動ドア。名前は`/doors/<id>/open`の`<id>`と同じ |
| lift | エレベーター。名前は`/elevators/<id>/…`の`<id>`と同じ。各階のかごの中心まで lane が入る |

- 座標は Nav2 の地図と同じ(m、`cartesian_meters`)。RMF とロボットの座標の変換は要らない。
- 自動ドアを書くと、RMF はドアのアダプターが「開いた」と答えるまで手前で待つ。シミュレーションのドアはセンサーでも開くので、アダプターを用意しないなら`--no-doors`で外す。エレベーターもアダプターが要る。どちらのアダプターもこのプロジェクトには入っていない。
- ドアを通る lane は、ロボットがまだドアに掛からない位置から始まる。その余地が無いドアを lane が通るときは警告する。
- Nav2 の keepout の区域(車道・水・`keep_clear`)には lane を通さない。
- 充電場所・待機場所の印(`is_charger`など)は付けない。要るものは traffic-editor などで足す。
- 行き来できない場所があると、つながりごとに分けて警告する。lane が 1 本も付かない場所は、経路グラフには出ない。
- 通路は、近い場所どうしをつないだうえで、遠回り(まっすぐ行く道の 2 倍を超え、差が 1 m を超える)になるところに近道を足したもの。`rmf_map.png`で確かめ、気になるところは手で直す。大きいシーンでは数十秒かかることがある。
- シーンを直したら`nav-map`からやり直す(古い地図のままなら警告する)。

### MoveIt 2 の planning scene にする

机の上や台車の上のロボットアームを MoveIt 2 で動かすとき、部屋と家具を衝突物として読ませるファイルを作る。Isaac Sim は要らない(`usd-core`が要る)。

```bash
# 先に compose。<scene>/moveit/<名前>.scene を書く
uv run agentic-sim-world-gen moveit-scene <scene> --at 1.2 2.4 0.76 -90   # アームの台座の位置 x y z [m] と向き [度]
ros2 run moveit_ros_planning moveit_publish_scene_from_text --scene <scene>/moveit/<名前>.scene
```

2 行目は`move_group`を起動した後に、同じ`robot_description`が見えるところで実行する。

- `--at`を付けると、座標は台座が原点になり、台座から 2 m(`--within`)以内の物だけが入る。物が複数の部品でできているときは、近い部品だけが入る。付けないと全部がシーンの座標(`nav/map.yaml`の`map`と同じ)で入る。
- MoveIt はこのファイルを計画の座標系(SRDF の virtual joint の親。固定したアームなら`world`など)で読む。その原点が台座と違うときは、`--at`にはその原点の位置を渡す。
- 1 つの物が 1 つの衝突物になり、名前はシーンの id(`desk`など)。並べた物は 1 個ずつ別で、`racks/racks_r0c0`のようになる。部屋は`Room/Floor`・`Room/Wall_N`・`Room/Doors/<id>`など。`--skip desk racks_r0c0`で外せる(つかむ物、アームが付いている台など。`racks`なら並び全体。物と部屋の部品が同じ名前のときは物だけ)。
- 形は見えている形のメッシュで、外形の箱ではない。棚の段の間に手を入れられる。自動ドアは閉じた形で入る。
- 細かいメッシュ(1 つの物で 2 万三角形より多い。`--max-triangles`)は、近い点をまとめて粗くする。元の表面と粗くした表面の離れは最大 14 mm で、細い棒なども消えずに残る。使った値は物ごとに表示する。そこまで粗くしても多い物は、そのまま入れて警告する。隙間をぎりぎり通す計画では、このずれの分の余裕を取る。
- 検索で見つからなかった物や、アセットを読めなかった物はファイルに入らず、警告に名前が出る。計画ではそこが空いている扱いになるので、別のアセットに替えるか、手で衝突物を足す。
- メッシュは表面だけなので、アームの部品が厚い物の内側に完全に入った姿勢は衝突にならない。
- 続けて別のファイルを読ませても、前の物は残る(同じ名前の物だけ置き換わる)。シーンを変えたら、compose とこのコマンドをやり直す。物理で落ち着いた後の位置は入らない。

確かめたこと(Jazzy の MoveIt 2.12.4、Panda のモデル、見本の書斎)：

| 姿勢 | 結果 |
|---|---|
| 本棚の段の間(高さ約 25 cm の隙間)に指先を約 9 cm 入れる | 衝突なし。本棚を外形の箱に替えると衝突 |
| 棚板の高さに手を置く、手先を机の天板より下げる | 衝突(相手の名前は`bookshelf`、`desk`) |
| 初期姿勢から段の間まで OMPL で計画 | 成功。関節をまっすぐ補間すると本棚に当たるが、計画した経路は 160 点を調べて当たる点なし |
| 台座を机の天板と同じ高さに置く(`--at`の z = 天板の高さ) | 初期姿勢は衝突なし |

10 MB・37 万三角形のファイル(工場の見本、`--at`なし)も読めて、読み込みを始めてから 5 秒ほどで入った。細かいメッシュの多いシーンは書き出しに時間とメモリを使う(データセンターの見本で約 1 分、14 GB。`--at`なしだとファイルも 269 MB になる)。広いシーンでは`--at`を付ける。

![本棚の段の間に手を入れた姿勢。左がこのファイル、右が外形の箱](images/moveit_scene.png)

### SLAM の地図を作って採点する

slam_toolbox などで作った地図を、シーンから作った正解の地図と比べて点数にする。

```bash
sudo apt install ros-jazzy-slam-toolbox    # rosdep でも入る
ros2 launch <name> bringup.launch.py slam:=true isaac_python:=<isaac venv>/bin/python    # 地図だけなら nav2:=false
# rviz の目的地や teleop でひと回りしてから
ros2 run nav2_map_server map_saver_cli -f <path>/slam
uv run agentic-sim-world-gen slam-eval <scene> --map <path>/slam.yaml    # --isaac で collider から作った正解と比べる
```

`slam-eval`は map_server 形式の地図(mode は trinary と scale)なら、slam_toolbox 以外で作ったものも読む。`--map`を省くと正解の地図だけを書く。MCP では`agentic-sim-world-gen-mcp`の`slam_eval`。

- **正解の地図**(`nav/slam_truth.{pgm,yaml}`)は、シーンを LiDAR の高さ(±2 cm)で切ったもの。`nav/map.*`はロボットの高さまでにある物を全部塗るので、LiDAR に見えないテーブルの天板なども入り、SLAM の地図との比較には向かない。高さは`ros/robot.json`の`lidar.z`で、`--scan-height`でも渡せる。ロボットが出発する床からの高さなので、一段高い床から出発するときはその分だけ上で切る。
- 既定は物の外形の箱で作る。`--isaac`は Isaac Sim の collider から作る(同じシーンなら 2 回目から再利用)。`/scan`が当たるのは collider なので、椅子の脚のように箱と形が違う物があるときは`--isaac`で比べる。
- **位置合わせ**: シーンの座標とロボットの出発点の両方を初期値に、±0.5 m・±6° の範囲で一番合う位置を探してから比べる。ずれは`alignment`に出る。どちらからも遠いときは`--initial-pose X,Y,YAW`、合わせずに比べるときは`--no-align`。
- 出口や部屋の間のドアの開口は採点しない(開いていたか閉じていたかで変わるため)。

| 値(`nav/slam_eval.json`) | 意味 |
|---|---|
| `score` | 0〜1。`accuracy.within_tolerance`と、正解の面の全部(調べていない面も含む)のうち見つけた割合の調和平均 |
| `accuracy` | SLAM が壁とした点から正解の面までの距離。平均、95 % 点、許容(既定は 0.1 m と 2 セルの大きい方)に入った割合 |
| `completeness.found` | 調べた範囲の正解の面のうち、SLAM の地図にある割合。`missing_objects`は半分以上が抜けた物 |
| `completeness.explored` | 正解の面のうち、SLAM の地図が unknown のままでない割合。走り足りないとここが下がり、`found`は下がらない |
| `free_floor_mapped` | 出発点から続く床のうち、SLAM の地図で free になった割合 |

`nav/slam_eval.png`は重ねた絵(黒: 見つけた面、赤: 抜けた面、青: 調べていない面、緑: SLAM の点、橙: 許容から外れた SLAM の点)。

制限:

- `slam:=true`の`map`の原点はロボットの出発点で、シーンの座標ではない。`places.json`の座標はそのままでは目的地にできない。立ち入り禁止と速度制限のマスクも起動しない。`nav2_eval`は AMCL の自己位置を待つので使えない。
- slam_toolbox 2.8.5(Jazzy の apt)は、地図の +x・+y の端にある壁を落とすことがある。その壁は`missing_objects`に出る。
- Isaac Sim の`/odom`には誤差が無い。点数は、実機で同じ設定を使ったときより良く出る。

### 3D の地図を作る

段差のある床・階段・屋外のように、2D の地図では高さが分からないシーン向けに、シーンの形から 3D の地図を作る。Isaac Sim は要らない。

```bash
uv run agentic-sim-world-gen compose <scene>
uv run agentic-sim-world-gen map-3d <scene>       # --resolution(0.05 m)、--closed-doors
```

MCP では`nav_map`に`map_3d=true`を付ける(`--closed-doors`は CLI だけ)。

| ファイル | 中身 |
|---|---|
| `nav/map3d.pcd` | 点群(PCD v0.7、binary、x y z)。occupied のボクセルごとに、実際の面の上の点が 1 つ |
| `nav/map3d.bt` | OctoMap(binary) |
| `nav/map3d.json` | 解像度、範囲、ボクセルの数、開けたドア、地図に入らなかった物 |

座標はシーンのままで、`nav/map.yaml`の`map`と同じ。`slam:=true`の`map`はロボットの出発点が原点なので合わない。

センサーで見た地図ではなく、形から計算した正解の地図。

- **occupied**: free に接している面。上面が z = 0 の床は、その下のボクセル(−0.05〜0 m)に入る。
- **free**: 2D の地図で走れる床の上の空間から、面を越えずにつながる所の全部。机の下や棚の段の間も入る。
- **unknown**(書かない): 物・壁・床・閉じた家具の中、床の下、部屋の外。

何が入るか:

- `scene.usda`の見えている形(purpose が default と render)。collider ではない。
- ガラスは occupied。実際の LiDAR は素通しするので、LiDAR で作った地図とはここが違う。
- 自動ドアの扉は、ロボットが来ると開くので外す。`--closed-doors`で入れる。
- 物の位置は配置したとおりで、物理で落ち着いた後ではない。ロボットは入らない。
- 細分割曲面は細分割する前の形、骨格のあるメッシュは元の姿勢、透過の模様(葉など)は板のまま。曲線と点だけの物、NaN を含む形は入らず、`warnings`に名前が出る。

どちらのファイルも面だけを持つので、中身の詰まった物も中は空になる。範囲は 2D の地図と同じで、上は範囲の中で一番高い物まで(床から少なくとも 2 m、最大 50 m)。大きすぎるシーンでは、2D の地図と同じく解像度を粗くする(使った値は`resolution`)。

ROS 2 で読むとき(Jazzy、`ros-jazzy-octomap-server`):

```bash
ros2 run octomap_server octomap_server_node --ros-args -p octomap_path:=<scene>/nav/map3d.bt -p frame_id:=map \
  -p occupancy_min_z:=0.1 -p occupancy_max_z:=1.0
```

`occupancy_min_z`と`occupancy_max_z`は、`/projected_map`で障害物に数える高さの範囲。既定のままだと床も障害物になり、free が無くなる。床からの高さではなく`map`での高さなので、0.1 m より高い床は障害物になる。段差のあるシーンの 2D の地図には`nav/map.*`を使う。

### ガラスと鏡を LiDAR が見誤る場合を試す

`/scan`は、ふだんはガラスも鏡も普通の壁と同じように見える。`optics:=true`で起動すると、光線がガラスを通り抜けて向こう側の物までの距離になり、鏡では反射した先の物までの距離になる(鏡の奥に部屋が続いているように見える)。

```bash
ros2 launch <package> bringup.launch.py nav2:=true optics:=true
```

- 前に作ったパッケージの launch はこの引数を読まない。`ros2-pkg`と`colcon build`をやり直す。
- `ros_run.py`を直接起動するとき(`sim:=false`など)は、`--optics`と`--glass-seen-deg`を付ける。MCP の`sim_start`・`bringup_start`には、この引数は無い。
- 対象は、属性`agentic_sim_world_gen:scan`(`"glass"`か`"mirror"`)が付いた prim と、その下のコライダー。見た目の材質からは決めない。生成した自動ドア(`auto_sliding`)と窓のガラスには付いている(前に作ったシーンは`compose`からやり直す)。窓や扉をアセットで埋めた場合は付かない。
- `glass_seen_deg:=5`のようにすると、ガラスに正面から当たる光線(法線からの角度がこの値以内)だけはガラスまでの距離を返す。既定の 0 は、まったく見えない。
- 通り抜けと反射は、1 本の光線につき合計 8 回まで。当たる物が無ければ`inf`。

自分のガラスや鏡には、次のように付ける。`add-robot`をやり直すと`ros/robot.usda`は作り直されるので、そのたびに実行する。

```python
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics

stage = Usd.Stage.Open("out/study/ros/robot.usda")
wall = UsdGeom.Cube.Define(stage, "/World/GlassWall")  # 厚み 2 cm、幅 3.6 m、高さ 2 m
wall.CreateSizeAttr(1.0)
wall.AddTranslateOp().Set(Gf.Vec3d(3.5, 3.2, 1.0))
wall.AddScaleOp().Set(Gf.Vec3f(0.02, 3.6, 2.0))
UsdPhysics.CollisionAPI.Apply(wall.GetPrim())
wall.GetPrim().CreateAttribute("agentic_sim_world_gen:scan", Sdf.ValueTypeNames.Token).Set("glass")  # 鏡は "mirror"
stage.GetRootLayer().Save()
```

LiDAR に見えないガラスは、costmap の障害物にもならない。対策は、ガラスのある場所を keepout マスクに入れること。`nav-map`の後、`ros2-pkg`の前に実行する(`nav-map`をやり直すとマスクも書き直される。この例は、シーンの keepout と速度制限のマスクを置き換える)。

```python
import json
from pathlib import Path
from agentic_sim_world_gen import nav

d = Path("out/study/nav")
j = json.loads((d / "nav.json").read_text())
(nx, ny), (ox, oy) = j["size"], j["origin"]
g = nav.Grid(ox, oy, j["resolution"], nx, ny, [[nav.FREE] * nx for _ in range(ny)], source="keepout")
for i, k in g.cells_in([(3.45, 1.4), (3.55, 1.4), (3.55, 5.0), (3.45, 5.0)]):  # ガラスの床の範囲 [m]
    g.cells[k][i] = nav.OCCUPIED
nav.write_masks({"keepout": (g, {"areas": [{"id": "glass"}], "cells": g.count(nav.OCCUPIED)})}, d)
```

Isaac Sim 6.1.0・TurtleBot3 Burger・Nav2 で、7 × 5 m の部屋に、地図に無いガラスの壁(南に 1.4 m のすき間)と、南の壁に幅 5 m の鏡を置き、ガラスの向こうの目的地へ 3 回ずつ走らせた結果(Nav2 の最高速度を 0.22 m/s に下げる前の 0.5 m/s で測った)。

| `/scan` | 対策 | 着いた | かかった時間(sim) | ガラスと車体の中心の最小距離 | AMCL の誤差の最大 |
|---|---|---|---|---|---|
| 既定(ガラスが見える) | なし | 3/3 | 31〜35 秒 | 0.36〜0.38 m | 0.10〜0.12 m |
| `optics:=true` | なし | 0/3 | 90 秒で打ち切り | 0.04 m(車体が当たっている) | 0.04〜0.06 m |
| `optics:=true` | keepout マスクにガラス | 3/3 | 30〜31 秒 | 0.32〜0.38 m | 0.06〜0.11 m |

- ガラスが見えないと、経路はガラスを突き抜けて引かれる。ロボットはガラスに当たって止まり、costmap に何も現れないので、計画し直しても同じところへ向かう。
- keepout マスクに入れると、ガラスが見えないままでも南のすき間を回って着く。
- 鏡があると、`/scan`の 360 本のうち最大 139 本が壁の裏側の点になった。この部屋では裏側が地図の壁の外なので、経路にも自己位置にも影響しなかった。通路の途中や部屋の角にある鏡は試していない。
- どの条件でも実時間の 1.0 倍で動いた。`/scan` 1 回の計算は、8〜11 ms から 21〜27 ms に増えた。

言えないこと:

- 実際の LiDAR がどのくらいガラスを見落とすかは、機種・波長・角度・汚れで変わり、ここでは測っていない。`optics:=true`は「まったく見えない」という最悪の場合を試すためのもの。
- ガラスの表面での弱い反射、屈折、くもった鏡、強度(intensity)は再現しない。カメラの深度画像も変わらない。

### ラグの縁やケーブルを越えられるか

`scripts/isaac/traverse.py`は、`add-robot`で作った`ros/robot.usda`のロボットを、段差・ケーブル・物の上へまっすぐ走らせ、越えられたかを表にする。シーンは使わず、試すものはその場で作る。Isaac Sim の Python(`<venv>`)で動かす。

```bash
<venv>/bin/python scripts/isaac/traverse.py <scene>/ros/robot.usda \
    --lanes rug:6 rug:10@45 cable:6 usd:cord/model.usdc --speeds 0.2 0.47 --out traverse.json
```

- `rug:<mm>`は生成ラグと同じ斜めの縁の板、`plate:<mm>`は角が直角の板、`cable:<mm>`は床に固定した丸いケーブル(`cables:`は 2 本)、`usd:<ファイル>`は床に置いた物、`rigid:<ファイル>`はその柔らかい物を同じ大きさ・質量・摩擦の硬い物に置き換えたもの(比べるため)。`@<度>`は進む向きと縁の角度(90 が正面)、`/<値>`は摩擦係数。
- 指令は前進だけで、向きのずれは直さない。「越えた」は、車体の全部が通り過ぎたとき。物を前へ押したまま着いたときは`pushed`で、越えた数に入れない。
- 物理は`ros_run.py`と同じ GPU で計算する。`--cpu`は境目で違う結果になる(TurtleBot3 が 0.47 m/s で 9 mm のケーブルを越えたのは、GPU で 20 回中 2 回、CPU で 80 回中 75 回)。
- 毎回、出発点と左右の車輪の角度を乱数で変える(`--seed`)。境目では 5 回だと足りない。

Isaac Sim 6.1.0 で 20 回ずつ走らせた結果。最も遅いときの速さ・傾き・向きのずれは、20 回のうち最も悪い値(後ろへ戻された回の速さは 0.00 m/s と書く)。

**TurtleBot3 Burger**(車輪の直径 66 mm、実機の最高速度は 0.22 m/s)

| 越えるもの | 0.2 m/s: 越えた | 最も遅い | 傾き | 向き | 0.47 m/s: 越えた | 最も遅い | 傾き | 向き |
|---|---|---|---|---|---|---|---|---|
| 平らな床 | 20/20 | 0.19 m/s | 1° | 1° | 20/20 | 0.45 m/s | 1° | 1° |
| 斜めの縁 2 mm | 20/20 | 0.17 m/s | 4° | 1° | 20/20 | 0.34 m/s | 13° | 3° |
| 斜めの縁 4 mm | 20/20 | 0.10 m/s | 9° | 2° | 20/20 | 0.26 m/s | 14° | 5° |
| 斜めの縁 6 mm | 20/20 | 0.03 m/s | 11° | 39° | 20/20 | 0.14 m/s | 15° | 46° |
| 斜めの縁 7 mm | 20/20 | 0.04 m/s | 14° | 45° | 18/20 | 0.00 m/s | 15° | 94° |
| 斜めの縁 8 mm | 15/20 | 0.00 m/s | 13° | 92° | 15/20 | 0.00 m/s | 17° | 112° |
| 斜めの縁 10 mm | 0/20 | 0.00 m/s | 3° | 2° | 1/20 | 0.00 m/s | 13° | 120° |
| ケーブル 3.5 mm | 20/20 | 0.12 m/s | 5° | 2° | 20/20 | 0.38 m/s | 16° | 2° |
| ケーブル 5 mm | 20/20 | 0.09 m/s | 5° | 7° | 20/20 | 0.30 m/s | 16° | 3° |
| ケーブル 6 mm | 14/20 | 0.00 m/s | 7° | 52° | 17/20 | 0.00 m/s | 16° | 90° |
| ケーブル 7 mm | 7/20 | 0.00 m/s | 7° | 52° | 13/20 | 0.00 m/s | 16° | 90° |
| ケーブル 8 mm | 0/20 | 0.00 m/s | 5° | 53° | 6/20 | 0.00 m/s | 16° | 89° |
| ケーブル 9 mm | 0/20 | 0.00 m/s | 1° | 1° | 2/20 | 0.00 m/s | 14° | 53° |
| ケーブル 5 mm を 2 本 | 19/20 | 0.00 m/s | 8° | 51° | 20/20 | 0.03 m/s | 18° | 11° |
| 斜めの縁 6 mm(摩擦 0.3) | 6/20 | 0.00 m/s | 10° | 92° | 10/20 | 0.00 m/s | 14° | 93° |
| 斜めの縁 6 mm(摩擦 0.5) | 19/20 | 0.00 m/s | 11° | 92° | 20/20 | 0.16 m/s | 16° | 32° |
| 斜めの縁 6 mm(45°) | 20/20 | 0.03 m/s | 5° | 52° | 20/20 | 0.24 m/s | 9° | 16° |
| ケーブル 6 mm(45°) | 20/20 | 0.02 m/s | 6° | 45° | 20/20 | 0.15 m/s | 9° | 49° |

**Nova Carter**(駆動輪の直径 280 mm)

| 越えるもの | 0.2 m/s: 越えた | 最も遅い | 傾き | 向き | 0.47 m/s: 越えた | 最も遅い | 傾き | 向き |
|---|---|---|---|---|---|---|---|---|
| 平らな床 | 20/20 | 0.20 m/s | 0° | 2° | 20/20 | 0.47 m/s | 0° | 1° |
| 斜めの縁 10 mm | 20/20 | 0.17 m/s | 1° | 1° | 20/20 | 0.43 m/s | 1° | 2° |
| 斜めの縁 20 mm | 20/20 | 0.11 m/s | 2° | 2° | 20/20 | 0.36 m/s | 2° | 3° |
| 斜めの縁 30 mm | 18/20 | 0.00 m/s | 4° | 5° | 20/20 | 0.28 m/s | 4° | 2° |
| 直角の縁 45 mm | 0/20 | 0.00 m/s | 5° | 5° | 16/20 | 0.00 m/s | 5° | 12° |
| 直角の縁 60 mm | 0/20 | 0.00 m/s | 7° | 13° | 0/20 | 0.00 m/s | 7° | 16° |
| ケーブル 9 mm | 20/20 | 0.17 m/s | 1° | 1° | 20/20 | 0.43 m/s | 1° | 1° |
| ケーブル 15 mm | 20/20 | 0.16 m/s | 2° | 1° | 20/20 | 0.40 m/s | 2° | 2° |
| ケーブル 25 mm | 20/20 | 0.10 m/s | 3° | 1° | 20/20 | 0.32 m/s | 3° | 1° |
| ケーブル 9 mm(30°) | 20/20 | 0.12 m/s | 1° | 6° | 20/20 | 0.40 m/s | 1° | 5° |

- TurtleBot3 が毎回越えたのは、6 mm までの縁と 5 mm までのケーブル(まっすぐ、摩擦は既定)。それより高いと回によって止まり、越えても向きが大きく変わることがある。
- Nova Carter は、20 mm の縁と 25 mm のケーブルを毎回越えた。30 mm の縁は、0.2 m/s だと止まることがある。
- シーンの生成ラグは、ふだんは厚みに関係なく 1 mm の当たり判定なので、ロボットは縁で止まらない。`set_collider`で`box`にすると、実際の厚みと斜めの縁で当たる(上に載せた家具は厚みのぶん持ち上がる)。

#### 柔らかいラグとぬいぐるみ

ラグ・服・ぬいぐるみは変形体(deformable)として計算する。`--turn`を付けると、物の真ん中から始めて、その場で 360° 旋回する。

```bash
<venv>/bin/python scripts/isaac/traverse.py <scene>/ros/robot.usda --turn \
    --lanes flat usd:rug/model.usdc rigid:rug/model.usdc
```

Nova Carter の結果(1 条件 5 回)。12 mm のラグ(1.2 × 1.8 m、5.6 kg)と、高さ 30 cm・276 g のぬいぐるみで、どちらも[USDCraft-Daily-10K](https://huggingface.co/datasets/nvidia/USDCraft-Daily-10K)(Apache-2.0)のもの。

| 走らせ方 | 柔らかいまま | 硬い代用品 |
|---|---|---|
| ラグの上で旋回(1 rad/s) | 1 周できた(360° の 9 割以上) 0/5 | 5/5(何もない床でも 5/5) |
| ラグを横切る 0.2 m/s | 越えた 5/5、最も遅い 0.17 m/s | 5/5、0.17 m/s |
| ラグを横切る 0.47 m/s | 5/5、0.43 m/s | 5/5、0.43 m/s |
| ぬいぐるみに当たる 0.2 m/s | 止まった 5/5 | 止まった 4/5、押した 1/5 |
| ぬいぐるみに当たる 0.47 m/s | 止まった 5/5 | 止まった 2/5、押した 3/5 |

- 変形体は、計算の反復回数が既定(32 回)だと車輪に押されて床の下へ沈み、車輪は布の上ではなく床の上を走る。`traverse.py`は 255 回にする。自分のシーンに変形体を置くときも`physxDeformableBody:solverPositionIterationCount`を上げる。
- 車輪が布を突き抜けて床の上を走った回は、`through`と出て、越えた数に入らない。両輪で踏む平らな物のための判定で、丸まった服や引きずられた布では、突き抜けていなくても出ることがある。`--turn`では調べない。
- 服(T シャツ・靴下)の結果は、255 回でも使えない。布が床の下へ沈む。
- TurtleBot3 と柔らかいラグの結果も使えない。縁に当たると前へつんのめり、60° を超えて倒れる。モデルの車体の重心が車軸の真上にあるため。TurtleBot3 では硬い板(`rug:<mm>`か`rigid:`)で調べる。
- `/scan`には柔らかい物が映らない。`ros_run.py`の LiDAR は PhysX の raycast で、Isaac Sim 6.1 の raycast は変形体に当たらない。Nav2 が柔らかい物を避けるかは試せない。

#### この結果で言えないこと

- 摩擦係数は実際の床やラグで測った値ではない。境目の近く(TurtleBot3 で 6〜9 mm、Nova Carter で 30〜45 mm)は、実機で確かめる。
- TurtleBot3 の結果は、車体の重心の位置で変わる。実機の重心は測っていない。重心を 4 cm 後ろ・高さ 7 cm にすると、0.2 m/s で 6 mm の縁を越えたのは 10 回中 3 回、5 mm のケーブルは 0 回だった(アセットの値ではどちらも 10 回)。
- `rug:<mm>`は硬い板で、毛足は沈まず縁もめくれない。ケーブルや服が車軸に巻き付くことは再現しない。

### コンテナの中で

コンテナの中で`sim:=true`にするには Vulkan が要る。`--gpus all`、`NVIDIA_DRIVER_CAPABILITIES`に`graphics`(または`all`)、イメージに NVIDIA の Vulkan ICD を置く(`vulkaninfo`で確かめる)。
Isaac Sim の venv とシーンはホストと同じパスでマウントし(例`-v $HOME:$HOME -e HOME=$HOME`)、ホストと同じユーザーで、`--net host`で動かす。

## 3. ROS 2 側の MCP サーバー

`ros2/agentic_sim_world_gen_ros`は ROS 2 の上で動く MCP サーバー。シーンのファイルを読み(agentic-sim-world-gen は import しない)、生成したパッケージを動かす。

```bash
source /opt/ros/jazzy/setup.bash
python3 -m venv --system-site-packages ~/.venvs/agentic-sim-world-gen-ros
~/.venvs/agentic-sim-world-gen-ros/bin/pip install 'mcp>=2.3,<3'
export PYTHONPATH=~/.venvs/agentic-sim-world-gen-ros/lib/python3.12/site-packages:$PYTHONPATH
colcon build --base-paths ros2 <scene>/ros2_pkg
source install/setup.bash
ros2 run agentic_sim_world_gen_ros agentic-sim-world-gen-ros-mcp
```

MCP クライアントの設定に登録する。`<repo>`・`<venv>`・`<scenes dir>`は自分の場所に置き換える。

```json
{
  "mcpServers": {
    "agentic-sim-world-gen-ros": {
      "command": "bash",
      "args": ["-c", "source /opt/ros/jazzy/setup.bash && source <repo>/install/setup.bash && exec ros2 run agentic_sim_world_gen_ros agentic-sim-world-gen-ros-mcp"],
      "env": {
        "PYTHONPATH": "<venv>/lib/python3.12/site-packages",
        "AGENTIC_SIM_WORLD_GEN_OUT": "<scenes dir>"
      }
    }
  }
}
```

| ツール | 内容 |
|---|---|
| `list_scenes`、`check_scene`、`nav_inputs` | シーンを探し、ファイルと format_version を確かめ、場所・ロボット・地図を返す |
| `bringup_start`、`bringup_status`、`bringup_stop` | パッケージの`bringup.launch.py`を裏で起動する / 状態を見る / 止める。同時に 1 つだけ。`sim=true`では`isaac_python`が必須で、`scene.usda`がシーンより古いと`bringup_start`が warning を返す。動いているシーンをもう一度起動すると(`isaac_python`が無くても)`already_running`を返す。`bringup_stop`と、`bringup_stop`なしで終わった launch のあとの`bringup_start`は、その launch の残り(Isaac Sim・Nav2・rviz2)も止める |
| `check_topics` | `/clock`・`/tf`・`/scan`・`/odom`(カメラがあればそのトピックも)に publisher がいて、メッセージが届いたか。中身のおかしい所も返す([トピックがおかしいとき](#トピックがおかしいとき)) |
| `nav2_eval` | 動いている Nav2 にシーンの場所を順に目的地として渡し、`<scene>/nav2_eval/eval.json`に書く |
| `sdg_bag` | 合成データ(`agentic-sim-world-gen sdg`)を rosbag2 に変換する。シミュレーターも launch も要らない([合成データを rosbag2 にする](#合成データを-rosbag2-にする)) |

ふつうは`bringup_start`(`sim=true`、`nav2=true`)→ ok になるまで`check_topics` → `nav2_eval`の順に呼ぶ。
`nav2_eval`は Nav2 が目的地を受け付けるまで待つ。`nav2: "not_ready"`が返ったら、もう一度呼ぶ。場所ごとに`status`(`reached`・`off_goal`・`stuck`・`timeout`・`nav_failed`・`plan_failed`)を返し、着かなかったときは止まった所の近くの物体を挙げる。
その物体を動かし(`move_object`)、`compose_scene`(編集では`scene.usda`は書き直されず、ロボットのレイヤーはそれを取り込む)、`nav_map`と`ros2_package`をやり直し、`bringup_stop`と`bringup_start`で起動し直して、もう一度`nav2_eval`を呼ぶ。

`nav2_eval`の追加の引数:

- `reset_start=true`: 目的地ごとに、ロボットを出発点(`robot.json`の pose)へ戻してから走らせる。既定は、前の目的地で止まった所から次へ向かう。そのままだと、ある場所の結果が前の場所の終わり方に左右されるので、置き場所を比べるときはこちらを使う。戻すのは出発点だけ。戻せなかったときは`reset: "failed"`、AMCL が落ち着かないときは`localization: "not_converged"`を返し、残りの場所は`not_run`に入る。
- `record=true`: 評価の間のトピック(`/clock`・`/tf`・`/tf_static`・`/odom`・`/cmd_vel`・`/plan`・`/amcl_pose`・`/speed_limit`・`/map`と scan)を、rosbag2(MCAP)で`<scene>/nav2_eval/bag/`に記録する(前の記録は置き換える)。カメラは記録しない。`ros2 bag play <scene>/nav2_eval/bag`で再生する。
- `record_camera=true`: カメラのトピック(カラー・深度・それぞれの camera_info)も記録する(`add-robot --camera`で作ったロボットが要る)。`record`を付けなくても記録する。640×480・5 Hz で 17.5 秒が 184 MiB だったので、短い走行に使う。

`reset_start`は Isaac Sim で動かしているときに使える(`ros_run.py`が`/reset_pose`を受ける。`loopback:=true`では使えない)。この機能より前に作ったパッケージは、`ros2-pkg`を実行し直す。

### 合成データを rosbag2 にする

`sdg_bag(scene)`は、`agentic-sim-world-gen sdg`(`generate_data`)が書いた画像・深度・ラベルを、ROS 2 の認識ノードで読める bag にする。先に`sdg`を実行しておく(`sdg`には Isaac Sim が要る。`sdg_bag`には要らない)。

| トピック | 型 | 内容 |
|---|---|---|
| `/camera/image_raw` | sensor_msgs/Image(rgb8) | カラー |
| `/camera/depth/image_raw` | sensor_msgs/Image(32FC1) | 深度 [m](画像面からの距離。何も無い所は inf) |
| `/camera/camera_info`、`/camera/depth/camera_info` | sensor_msgs/CameraInfo | 歪みなしのピンホール。カラーと深度は同じカメラ |
| `/camera/semantic/image_raw` | sensor_msgs/Image(mono16) | クラス番号。0 はラベルなし。番号は全フレームで同じ |
| `/camera/label_info` | vision_msgs/LabelInfo | クラス番号と名前。最初に 1 件(transient_local) |
| `/camera/detections` | vision_msgs/Detection2DArray | 2D の枠。`class_id`はクラス名、`id`は物体の prim path。壁と床の枠も入る |
| `/tf` | tf2_msgs/TFMessage | `map` → `camera_optical_frame`(カメラの位置と向き) |

- 再生は`ros2 bag play <scene>/sdg/bag --delay 3 --clock`。`--delay`は、受け取る側がつながる前に最初のフレームが流れるのを防ぐ。
- フレームは動画ではなく、別々の場所から撮った画像。1 フレームに 1 つの時刻を付け、間隔は`1/hz`秒(既定 1 秒)。
- 撮らなかった種類(`annotators`から外したもの)のトピックは作らず、結果の`off`に入る。ファイルの無いフレームの番号は`missing`に入る。真下を向いたカメラのフレームは、画像の上の向きが決まらないので飛ばし、`skipped`に入れる。
- 作り直すと前の bag を置き換える。失敗したときは前の bag が残る。`sdg`をやり直すと bag は消える。
- 大きさ: 1280×720 の 10 フレームで 79 MiB。

### トピックがおかしいとき

`check_topics`は受け取った中身も調べ、おかしい所を`problems`に原因から順に返す。それぞれに`code`・`what`(何が起きているか)・`next`(どうするか)が付く。シミュレーターが止まったので`/scan`も黙っている、のように原因から決まることは並べない。問題が無ければ約 1.5 秒で返る。あれば`timeout_s`(5 秒)まで待って、消えなかったものを返す。`/clock`が黙ったばかりのときは、さらに最大 2 秒待つ。

| `code` | 意味 |
|---|---|
| `not_running` | シミュレーターが動いていない。または`ROS_DOMAIN_ID`が違う |
| `sim_stopped` | sim 時間が進まないか、調べている間に`/clock`が止まった(起動中、一時停止、物理が止まった) |
| `two_simulations` | `/clock`の publisher が 2 つ以上ある(同じ`ROS_DOMAIN_ID`でシミュレーターが 2 つ動いている) |
| `no_data` | `/clock`の publisher はあるがデータが届かない(起動中、物理が止まった、DDS の設定) |
| `<名前>_missing` | そのトピックだけ publisher が無いか、sim 時間が進んでも届かない |
| `<名前>_type` | そのトピックに別の型のメッセージが流れている(ほかのノードが同じ名前を使っている) |
| `tf_broken`、`tf_stale`、`tf_nan` | tf のリンクが無い・古い(または`/clock`より先の時刻。`use_sim_time`の無いノード)・数でない。map → odom は AMCL・slam_toolbox・`map_to_odom`のどれかが動いているときだけ見て、いなければ`notes`に書く |
| `scan_stale`、`scan_blocked`、`scan_empty` | `/scan`が古いか`/clock`より先・半分より多くが`range_min`・地図では近くに物があるのに全部 inf |
| `scan_map_mismatch` | `/scan`の当たりの半分より多く(かつ全部の光線の 25% 超)が、`nav/map.yaml`で何も無い所にある(壁が地図と違う場所にある、ロボットが壁の中にいる) |

- `robot`は地図の中の実際の位置で、出発点と`/odom`から求める(AMCL や SLAM の推定ではない)。その場所の地図の値(`map`)、地図で説明できない当たりの割合(`scan_off_map`)、当たった光線の割合(`scan_hit`)が入る。
- 地図にある物を光線が通り抜けるのは問題にしない(机の下、開いたドア)。当たりが増えるのも、半分までは問題にしない(閉じたドア、人、鏡)。`optics:=true`では、ガラス越しの建物で`scan_map_mismatch`が出ることがある。
- そのため、0.5 m くらいまでのずれや 20° くらいまでの向きのずれは見逃すことがある。正方形に近い部屋では 90° 回っていても見逃す。`scan_off_map`が 0.2 を超えたら疑う(`scan_hit`が小さいときを除く)。しきい値は小さな部屋の地図 1 枚で決めた。
- 調べなかったことと理由は`notes`に入る(建物で`nav/map.yaml`が無い、当たりが 20 本より少ない、など)。

サーバーとテストの詳しいことは [ros2/README.md](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/ros2/README.md)(英語)。

## 4. テストからワールドを作る

シーンの仕様(JSON)を ROS 2 の action `/generate_world`で渡すと、シーン・USD・地図・ロボット・ROS 2 パッケージまで作り、パッケージの場所と名前付きの地点を返す。テスト基盤(scenario_execution や launch のテスト)や自作のノードから使う。Isaac Sim は要らない。

```bash
colcon build --base-paths ros2/agentic_sim_world_gen_interfaces ros2/agentic_sim_world_gen_ros && source install/setup.bash
ros2 run agentic_sim_world_gen_ros generate_world_server --ros-args \
  -p cli_command:="uv run --project <repo> agentic-sim-world-gen" -p output_root:=$HOME/worlds
```

別の端末から(`-f`で今の段階も出る):

```bash
ros2 action send_goal -f /generate_world agentic_sim_world_gen_interfaces/action/GenerateWorld \
  "{spec: <repo>/ros2/examples/scenario_execution/two_rooms_door.json, name: act_room, start: start_door}"
colcon build --base-paths ~/worlds/act_room/ros2_pkg && source install/setup.bash
ros2 launch act_room bringup.launch.py loopback:=true
```

Python から:

```python
from rclpy.action import ActionClient
from agentic_sim_world_gen_interfaces.action import GenerateWorld

client = ActionClient(node, GenerateWorld, "generate_world")
client.wait_for_server()
goal = GenerateWorld.Goal(spec=json.dumps(spec), name="act_room", replace=True)
future = client.send_goal_async(goal, lambda m: print(m.feedback.stage))
```

| 項目 | 中身 |
|---|---|
| goal | `spec`(仕様の JSON そのもの、またはサーバー側のファイルのパス)、`name`(`output_root`の下のフォルダー名。空なら仕様の`name`)、`robot`(空なら`turtlebot3_burger`)、`start`(出発点にする`places.json`の名前)、`camera`、`replace` |
| feedback | `stage`(`resolve`→`compose`→`nav-map`→`add-robot`→`ros2-pkg`)、`number`、`total` |
| result | `success`、`failed_stage`、`message`(失敗した段階の出力の末尾)、`scene_dir`、`package_name`、`package_path`、`places`(名前・種類・`map`での姿勢)、`log_path` |

- 自然文は受け付けない。仕様の JSON を渡す。パッケージのビルドと起動は呼ぶ側がする。
- パラメーターの既定は、`cli_command`が`agentic-sim-world-gen`、`output_root`が`AGENTIC_SIM_WORLD_GEN_OUT`(無ければ`~/agentic_sim_world_gen_scenes`)。
- パッケージ名は`name`と違うことがある(`Act-2`なら`act_2`)。result の`package_name`を使う。
- 同じ名前のシーンがあれば失敗する。`replace: true`なら作り直し、途中で失敗・取り消しになったら元のシーンに戻す(サーバーが強制終了したときは、同じ名前の次の goal の初めに戻す)。シーンでないフォルダーは置き換えない。
- 一度に作るのは 1 つ。作っている間の goal は断る(rejected)。同じ`output_root`を使う別のサーバーが作っている間は、受け付けた後に`failed_stage: input`で失敗する。
- 取り消すと、動いている段階の処理を止める。
- 覚えた好み(`agentic-sim-world-gen prefs`)は使わない。使うと、同じ goal でも人によって違うワールドになるため。
