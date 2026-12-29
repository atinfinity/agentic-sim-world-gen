# ROS 2 で使う

プレビュー(試験的)

できあがったシーンにロボット(TurtleBot3 Burger・Nova Carter・腕付きの Ridgeback Franka・台車を持ち上げる iw.hub・自分の URDF)を置き、ROS 2 Jazzy のパッケージ(launch・地図・Nav2 のパラメータ・rviz の設定)を書き出して、Isaac Sim の中で Nav2 で走らせる。
ROS 2 側の MCP サーバーが、そのパッケージの起動、トピックの確認、シーンの場所を目的地にした Nav2 の評価を行う。Nav2 だけを[シミュレーター無しで](use-ros2-launch.md#シミュレーター無しで-nav2-を動かす)動かすこともできる。

必要なもの:

- agentic-sim-world-gen で作り、compose 済みのシーン(`scene.usda`)
- pip で入れた Isaac Sim 6.1(ROS 2 Jazzy のブリッジのライブラリが同梱されている)。`loopback:=true`だけなら要らない
- `nav2_bringup`と`rviz2`の入った ROS 2 Jazzy(Ubuntu 24.04)。同じマシンでもコンテナでもよい


## 流れ

```mermaid
flowchart LR
  S["<b>シーン</b><br/>scene.usda"]
  subgraph F["ファイルを書く"]
    direction TB
    N["<b>nav-map</b><br/>地図と場所"] --> A["<b>add-robot</b><br/>ロボットを置く"] --> P["<b>ros2-pkg</b><br/>パッケージ"]
  end
  subgraph X["ros2 launch で動かす"]
    direction TB
    I["<b>Isaac Sim</b><br/>物理とセンサー"]
    V["<b>Nav2 + rviz2</b>"]
    I -- "/scan /odom<br/>/tf /clock" --> V
    V -- "/cmd_vel" --> I
  end
  M["<b>ROS 2 側の MCP サーバー</b><br/>起動、確認、評価"]
  S --> F --> X
  M -.-> X
  classDef repo fill:#536dfe2e,stroke:#536dfe
  classDef isaac fill:#76b9002e,stroke:#76b900
  class N,A,P,M repo
  class I isaac
```

ファイルを書くところまでは、Isaac Sim も ROS 2 も要らない(自分の URDF を使うときだけは、最初の変換に Isaac Sim の Python が要る)。

## 最短の手順

```bash
# ファイルを書く
uv run agentic-sim-world-gen nav-map <scene>
uv run agentic-sim-world-gen add-robot <scene>
uv run agentic-sim-world-gen ros2-pkg <scene>

# ROS 2 でビルドして起動する
source /opt/ros/jazzy/setup.bash
colcon build --base-paths <scene>/ros2_pkg
source install/setup.bash
ros2 launch <name> bringup.launch.py isaac_python:=<isaac venv>/bin/python rviz:=true
```

起動したら、rviz2 で目的地を指定すると走り出す。ROS 2 側に付ける環境変数(`FASTDDS_BUILTIN_TRANSPORTS`・`ROS_DOMAIN_ID`)は[ビルドと起動](use-ros2-launch.md)を参照。`<name>`は既定ではシーンのフォルダ名(ROS 2 のパッケージ名に使える形に直したもの)。GPU や Isaac Sim が無いときは、最後の行を`ros2 launch <name> bringup.launch.py loopback:=true rviz:=true`にする([`ros-jazzy-nav2-loopback-sim`が要る](use-ros2-launch.md#シミュレーター無しで-nav2-を動かす))。

![rviz2 の画面を上から見たところ。灰色の地図の中を、緑の線の経路が目的地へ伸びている](images/ros2_masks.png)

rviz2 での見え方。灰色が地図、赤い点が`/scan`、緑の線が Nav2 の経路。桃色の矢印は MCP サーバーの`nav2_eval`が送った目的地で、rviz2 で指定した目的地には出ない。青紫の帯(速度制限)と桃色の帯([立ち入り禁止の区域](use-ros2-facility.md#立ち入り禁止と速度制限))は、マスクの表示を手で足したもの。

## ページ

| ページ | 内容 |
|---|---|
| [ロボットとパッケージ](use-ros2-robot.md) | ロボットを置いてパッケージを書き出す、[自分のロボットを URDF から置く](use-ros2-robot.md#自分のロボットを-urdf-から置く)、[動きの限界](use-ros2-robot.md#ロボットの動きの限界) |
| [ビルドと起動](use-ros2-launch.md) | launch の引数、[物理が止まったとき](use-ros2-launch.md#物理が止まったとき)、[シミュレーター無しの Nav2](use-ros2-launch.md#シミュレーター無しで-nav2-を動かす)、[トピック](use-ros2-launch.md#トピック)、[コンテナ](use-ros2-launch.md#コンテナの中で) |
| [ドア・エレベーター・区域](use-ros2-facility.md) | [自動ドア](use-ros2-facility.md#自動ドア)、[エレベーター](use-ros2-facility.md#エレベーターで別の階へ行く)、[立ち入り禁止と速度制限](use-ros2-facility.md#立ち入り禁止と速度制限) |
| [地図と書き出し](use-ros2-maps.md) | [Gazebo](use-ros2-maps.md#gazebo-のワールド)、[Open-RMF](use-ros2-maps.md#open-rmf-の地図にする)、[MoveIt 2](use-ros2-maps.md#moveit-2-の-planning-scene-にする)、[SLAM の採点](use-ros2-maps.md#slam-の地図を作って採点する)、[3D の地図](use-ros2-maps.md#3d-の地図を作る) |
| [走行の試験](use-ros2-experiments.md) | [ガラスと鏡](use-ros2-experiments.md#ガラスと鏡を-lidar-が見誤る場合を試す)、[ラグとケーブル](use-ros2-experiments.md#ラグの縁やケーブルを越えられるか)、[2 台以上のロボット](use-ros2-experiments.md#2-台以上のロボットを同時に走らせる)、[階をまたぐ走行](use-ros2-experiments.md#階をまたぐ走行をくり返して評価する)、[物を運ぶ腕](use-ros2-experiments.md#物をつかんで別の家具へ運ぶ)、[引き出しと扉](use-ros2-experiments.md#引き出しや扉を開ける)、[冷蔵庫の中の物](use-ros2-experiments.md#冷蔵庫から物を取り出して運ぶ)、[テーブルの片付け](use-ros2-experiments.md#テーブルの物を片付ける)、[歩く人](use-ros2-experiments.md#人が歩く中で-nav2-を評価する)、[動いた家具](use-ros2-experiments.md#家具が動いた後に古い地図で-nav2-を評価する)、[言葉の指示](use-ros2-experiments.md#言葉の指示で走るエージェントを採点する)、[Nav2 が失敗するシーン](use-ros2-experiments.md#nav2-が失敗する小さいシーンを探し試験として残す) |
| [MCP サーバーとテスト](use-ros2-tools.md) | [ROS 2 側の MCP サーバー](use-ros2-tools.md#ros-2-側の-mcp-サーバー)、[合成データの rosbag2](use-ros2-tools.md#合成データを-rosbag2-にする)、[トピックがおかしいとき](use-ros2-tools.md#トピックがおかしいとき)、[テストからワールドを作る](use-ros2-tools.md#テストからワールドを作る)、[標準の simulation_interfaces](use-ros2-tools.md#標準の-simulation_interfaces-で操作する) |

これらのページの画像と動画に写っている物の出どころは [LICENSES.md](images/ros2_LICENSES.md)(英語)。
