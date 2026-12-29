# 地図と書き出し

[ROS 2 で使う](use-ros2.md)の一部。シーンから、ほかのツールで使う地図やワールドを作る。

## Gazebo のワールド

`nav_map`(`agentic-sim-world-gen nav-map`)は、地図と同じ材料から Gazebo(Harmonic、SDFormat 1.11)のワールド`nav/world.sdf`も書く。GPU の無いマシンで Nav2 を試すためのもの。Isaac Sim も`compose`も要らない。

```bash
uv run agentic-sim-world-gen nav-map <scene> --radius 0.22 --height 0.5
gz sim <scene>/nav/world.sdf
```

![左は 2D の地図、右は同じシーンの world.sdf を上から見た図。箱の色は上面の高さ](images/ros2_gazebo.png)

同じレストランの、左が`nav/map.pgm`、右が`nav/world.sdf`を上から見た図。色は物の上面の高さ。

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

## Open-RMF の地図にする

場所・通路・壁・自動ドア・エレベーターを、Open-RMF の建物地図(`<名前>.building.yaml`)に書き出す。`rmf_building_map_tools`がそのまま読む。

```bash
uv run agentic-sim-world-gen rmf-map <scene>          # 先に nav-map。<scene>/nav/<名前>.building.yaml と rmf_map.png
uv run agentic-sim-world-gen rmf-map out/two_floors   # building.json のフォルダー。先に各階のシーンで nav-map。階がレベル、エレベーターが lift になる
ros2 run rmf_building_map_tools building_map_generator nav <名前>.building.yaml nav_graphs   # nav_graphs/0.yaml が経路グラフ
```

![レストランの rmf_map.png。床の上に、場所の点とそれをつなぐ通路の線が描かれている](images/ros2_rmf.png)

レストランの`rmf_map.png`。橙の線が通路、紫の点が場所、青い丸が出発点になる場所、濃い緑がロボットの中心が通れる床。

| Open-RMF | 元 |
|---|---|
| level | シーン 1 つなら`L1`。建物なら`building.json`の階の名前と床の高さ |
| 名前付きの頂点 | `nav/places.json`の場所。建物では階の名前が前に付く(`F1_dock_shelf`) |
| lane(双方向、`graph_idx` 0) | ロボットの中心が通れるマスの中だけを通る。`nav-map`のロボットの大きさを使う |
| wall | 壁の中心線。ドアと開口で切る |
| door(`double_sliding`) | 自動ドア。名前は`/doors/<id>/open`の`<id>`と同じ |
| lift | エレベーター。名前は`/elevators/<id>/…`の`<id>`と同じ。各階のかごの中心まで lane が入る |

- 座標は Nav2 の地図と同じ(m、`cartesian_meters`)。RMF とロボットの座標の変換は要らない。
- 自動ドアを書くと、RMF はドアのアダプターが「開いた」と答えるまで手前で待つ。シミュレーションのドアはロボットが近づくだけでも開くので、アダプターを用意しないなら`--no-doors`で外す。エレベーターもアダプターが要る。どちらのアダプターもこのプロジェクトには入っていない。
- ドアを通る lane は、ロボットがまだドアに掛からない位置から始まる。その余地が無いドアを lane が通るときは警告する。
- Nav2 の keepout の区域(車道・水・`keep_clear`)には lane を通さない。
- 充電場所・待機場所の印(`is_charger`など)は付けない。要るものは traffic-editor などで足す。
- 行き来できない場所があると、つながりごとに分けて警告する。lane が 1 本も付かない場所は、経路グラフには出ない。
- 通路は、近い場所どうしをつないだうえで、遠回り(まっすぐ行く道の 2 倍を超え、差が 1 m を超える)になるところに近道を足したもの。`rmf_map.png`で確かめ、気になるところは手で直す。大きいシーンでは数十秒かかることがある。
- シーンを直したら`nav-map`からやり直す(古い地図のままなら警告する)。

## MoveIt 2 の planning scene にする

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
- 開く引き出しと扉は閉じた形で入り、横の`<名前>.json`の`moving`に、どの三角形が、どの軸で、どこまで動くかを書く。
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

## SLAM の地図を作って採点する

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

![slam_eval.png。部屋の壁と家具の輪郭が、見つけた面は黒、抜けた面は赤、調べていない面は青で描かれている](images/ros2_slam_eval.png)

制限:

- `slam:=true`の`map`の原点はロボットの出発点で、シーンの座標ではない。`places.json`の座標はそのままでは目的地にできない。立ち入り禁止と速度制限のマスクも起動しない。`nav2_eval`は AMCL の自己位置を待つので使えない。
- slam_toolbox 2.8.5(Jazzy の apt)は、地図の +x・+y の端にある壁を落とすことがある。その壁は`missing_objects`に出る。
- Isaac Sim の`/odom`には誤差が無い(launch の`odom_drift`で足せる)。点数は、実機で同じ設定を使ったときより良く出る。

## 3D の地図を作る

段差のある床・階段・屋外のように、2D の地図では高さが分からないシーン向けに、シーンの形から 3D の地図を作る。Isaac Sim は要らない。

```bash
uv run agentic-sim-world-gen compose <scene>
uv run agentic-sim-world-gen map-3d <scene>       # --resolution(0.05 m)、--closed-doors
```

MCP では`nav_map`に`map_3d=true`を付ける(`--closed-doors`は CLI だけ)。

![段差のある部屋と屋外の敷地の 3D の地図。色が濃いほど高い](images/ros2_map3d.png)

`map3d.bt`を描いたもの。上は段差と階段のある部屋(手前の壁を外してある)、下は屋外の敷地。色が濃いほど高い。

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
