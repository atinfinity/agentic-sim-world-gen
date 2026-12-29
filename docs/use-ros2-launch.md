# ビルドと起動

[ROS 2 で使う](use-ros2.md)の一部。先に[パッケージを書き出しておく](use-ros2-robot.md)。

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
| `slam` | `false` | AMCL(`nav2:=false`なら static TF)の代わりに slam_toolbox で[地図を作る](use-ros2-maps.md#slam-の地図を作って採点する)。`loopback:=true`とは一緒に使えない |
| `rviz` | `false` | rviz2 を起動する |
| `isaac_python` | なし | pip パッケージ`isaacsim`の入った venv の python。`sim:=true`では必須で、省くと理由を出して launch を終える |
| `scene_dir` | パッケージを作ったときのシーンのパス | シーンのフォルダ |
| `optics` | `false` | `true`で、`/scan`がガラスを通り抜け、鏡で反射する。`sim:=true`のときだけ効く([ガラスと鏡を LiDAR が見誤る場合を試す](use-ros2-experiments.md#ガラスと鏡を-lidar-が見誤る場合を試す)) |
| `glass_seen_deg` | `0` | `optics:=true`のとき、法線からこの角度 [°] 以内で当たる光線にはガラスが見える |
| `door_range` | `3` | 自動ドアが、この距離 [m] 以内のロボットに反応して開く。0 ならドアのセンサーだけ([自動ドア](use-ros2-facility.md#自動ドア)) |
| `simulation_interfaces` | `false` | `true`で、標準の`simulation_interfaces`のサービスを出す。`sim:=true`のときだけ効く([標準の simulation_interfaces で操作する](use-ros2-tools.md#標準の-simulation_interfaces-で操作する)) |
| `cpu` | `false` | `true`で、物理を GPU でなく CPU で計算する。ロボットが扉などを引くときに使う([引き出しや扉を開ける](use-ros2-experiments.md#引き出しや扉を開ける))。布など変形する物は GPU が要る |
| `people` | `0` | シーンの中を歩き回る人の数。spec に`actors: true`が要る([人が歩く中で Nav2 を評価する](use-ros2-experiments.md#人が歩く中で-nav2-を評価する)) |
| `people_seed` | `0` | 人の出発点と行き先を決める番号 |
| `scan_drop` | `0` | `/scan`の光線のうち失わせる割合(0 以上 1 未満。[センサーを悪くしながら Nav2 を評価する](use-ros2-experiments.md#センサーを悪くしながら-nav2-を評価する)) |
| `odom_drift` | `0` | `/odom`と`/tf`を、走った距離と回った角度のこの割合だけずらす(0 以上 1 未満) |
| `sensor_seed` | `0` | どの光線を失うか、どちらへずれるかを決める番号 |
| `seconds` | `0` | Isaac Sim を動かす秒数(0 は止めるまで)。Isaac Sim が終わると(時間切れでも、落ちても)launch ごと終わる |
| `hang_seconds` | `300` | Isaac Sim の 1 回の更新がこの秒数を超えたら終わる(0 で見ない)。[物理が止まったとき](#物理が止まったとき)を参照 |

`sim:=true`では、Isaac Sim を環境を作り直して起動する。`ROS_DISTRO`・`AMENT_PREFIX_PATH`・`PYTHONPATH`は渡さず、`LD_LIBRARY_PATH`は同梱の Jazzy のライブラリ、`RMW_IMPLEMENTATION=rmw_fastrtps_cpp`、`FASTDDS_BUILTIN_TRANSPORTS=UDPv4`にする。`ROS_DOMAIN_ID`は引き継ぐ。
ROS 2 側にも`FASTDDS_BUILTIN_TRANSPORTS=UDPv4`を付け、`ROS_DOMAIN_ID`はネットワーク上のほかの ROS 2 と重ならない番号にする。

初回はシェーダーのコンパイルがあり、トピックが出るまで数分かかる。

## 物理が止まったとき

PhysX はエラーのあとに止まることがあり、Isaac Sim 自体は動き続けるので、そのままではトピックがずっと黙る。`ros_run.py`はこれに気付いて終了コード 3 で終わり、launch も終わる。理由は画面と結果の JSON の`error`に、PhysX のエラーはその前のログに出る。終わるのは次のどちらか。

- 更新は続くのに、sim 時間が 300 回を超える更新かつ 5 秒を超えて進まない。タイムラインの一時停止は数えず、停止は数える。最初の更新でもう止まっていたら、すぐに終わる。
- 1 回の更新が`hang_seconds`を超えて戻らない。最初の更新はシェーダーのコンパイルで数分かかることがあるので、短くしすぎない。再生を始める前のステージの読み込みは見ていない。

前者は椅子 4 脚、後者は 8 脚を重ねて置いたときに起きた。重なっている物は離す。

## シミュレーター無しで Nav2 を動かす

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

## トピック

```mermaid
flowchart LR
  I["<b>Isaac Sim</b><br/>ros_run.py"]
  N["<b>Nav2</b><br/>AMCL・経路計画・制御"]
  R["rviz2・自分のノード"]
  I -- "/scan /odom<br/>/tf /tf_static /clock" --> N
  N -- "/cmd_vel" --> I
  I -- "/camera/...<br/>(--camera のとき)" --> R
  R -- "目的地" --> N
  classDef isaac fill:#76b9002e,stroke:#76b900
  class I isaac
```

| トピック | 内容 |
|---|---|
| `/clock` | シミュレーションの時刻 |
| `/odom`、`/tf` | 30 Hz。`odom`→`base_link` |
| `/tf_static` | `base_link`→`base_scan` |
| `/scan` | 5 Hz、360 本、0.16〜8.0 m(LDS-02 相当)。コリジョンへのレイキャスト |
| `/cmd_vel` | 入力(Twist)。次の指令が来るまで最後の指令を続ける |
| `/joint_states`、`/joint_command` | [腕のあるロボット](use-ros2-robot.md#腕のあるロボット)だけ。関節の角度の出力(60 Hz)と、入力(どちらも JointState) |
| `/lift/position`、`/lift/command` | [台車を持ち上げる AGV](use-ros2-robot.md#台車を持ち上げる-agv)だけ。昇降台の高さ [m] の出力(10 Hz)と、入力(どちらも Float32) |
| `/people/poses` | `people:=N`のとき、人の位置(PoseArray、`map`フレーム、10 Hz) |

これは TurtleBot3 Burger の値。Nova Carter のスキャンは 10 Hz、0.05〜30 m、フレームは`front_2d_lidar`。`ridgeback_franka`は 10 Hz、0.06〜10 m、フレームは`front_laser`。`iw_hub`は 10 Hz、0.1〜20 m、フレームは`base_scan`。URDF のロボットは spec の`lidar`の値になる。レイはロボットのヨーだけに従うので、本体が傾いても床をスキャンしない。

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

## コンテナの中で

コンテナの中で`sim:=true`にするには Vulkan が要る。`--gpus all`、`NVIDIA_DRIVER_CAPABILITIES`に`graphics`(または`all`)、イメージに NVIDIA の Vulkan ICD を置く(`vulkaninfo`で確かめる)。
Isaac Sim の venv とシーンはホストと同じパスでマウントし(例`-v $HOME:$HOME -e HOME=$HOME`)、ホストと同じユーザーで、`--net host`で動かす。
