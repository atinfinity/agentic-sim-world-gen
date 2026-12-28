# MCP サーバーとテスト

[ROS 2 で使う](use-ros2.md)の一部。Claude Code やテストから、シーンを ROS 2 で動かす。

## ROS 2 側の MCP サーバー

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
| `bringup_start`、`bringup_status`、`bringup_stop` | パッケージの`bringup.launch.py`を裏で起動する / 状態を見る / 止める。同時に 1 つだけ。`people=N`で N 人が[歩き回る](use-ros2-experiments.md#人が歩く中で-nav2-を評価する)。`sim=true`では`isaac_python`が必須で、`scene.usda`がシーンより古いと`bringup_start`が warning を返す。動いているシーンをもう一度起動すると(`isaac_python`が無くても)`already_running`を返す。`bringup_stop`と、`bringup_stop`なしで終わった launch のあとの`bringup_start`は、その launch の残り(Isaac Sim・Nav2・rviz2)も止める |
| `check_topics` | `/clock`・`/tf`・`/scan`・`/odom`(カメラがあればそのトピックも)に publisher がいて、メッセージが届いたか。中身のおかしい所も返す([トピックがおかしいとき](#トピックがおかしいとき)) |
| `nav2_eval` | 動いている Nav2 にシーンの場所を順に目的地として渡し、`<scene>/nav2_eval/eval.json`に書く |
| `sdg_bag` | 合成データ(`agentic-sim-world-gen sdg`)を rosbag2 に変換する。シミュレーターも launch も要らない([合成データを rosbag2 にする](#合成データを-rosbag2-にする)) |

ふつうは`bringup_start`(`sim=true`、`nav2=true`)→ ok になるまで`check_topics` → `nav2_eval`の順に呼ぶ。
`nav2_eval`は Nav2 が目的地を受け付けるまで待つ。`nav2: "not_ready"`が返ったら、もう一度呼ぶ。場所ごとに`status`(`reached`・`off_goal`・`stuck`・`timeout`・`nav_failed`・`plan_failed`)を返し、着かなかったときは止まった所の近くの物体を挙げる。
その物体を動かし(`move_object`)、`compose_scene`(編集では`scene.usda`は書き直されず、ロボットのレイヤーはそれを取り込む)、`nav_map`と`ros2_package`をやり直し、`bringup_stop`と`bringup_start`で起動し直して、もう一度`nav2_eval`を呼ぶ。

場所ごとの`freezes`は、着く前に 3 秒(シミュレーション時間)止まっていた回数。`loc_error_mean_m`と`loc_error_max_m`は、走行中の自己位置の誤差の平均と最大 [m]。人が歩いているときは`people`に、人数とロボットとの最短のすき間が入る。

`nav2_eval`の追加の引数:

- `reset_start=true`: 目的地ごとに、ロボットを出発点(`robot.json`の pose)へ戻してから走らせる。既定は、前の目的地で止まった所から次へ向かう。そのままだと、ある場所の結果が前の場所の終わり方に左右されるので、置き場所を比べるときはこちらを使う。戻すのは出発点だけ。戻せなかったときは`reset: "failed"`、AMCL が落ち着かないときは`localization: "not_converged"`を返し、残りの場所は`not_run`に入る。
- `record=true`: 評価の間のトピック(`/clock`・`/tf`・`/tf_static`・`/odom`・`/cmd_vel`・`/plan`・`/amcl_pose`・`/speed_limit`・`/map`・出ていれば`/ground_truth/odom`と scan)を、rosbag2(MCAP)で`<scene>/nav2_eval/bag/`に記録する(前の記録は置き換える)。カメラは記録しない。`ros2 bag play <scene>/nav2_eval/bag`で再生する。
- `record_camera=true`: カメラのトピック(カラー・深度・それぞれの camera_info)も記録する(`add-robot --camera`で作ったロボットが要る)。`record`を付けなくても記録する。640×480・5 Hz で 17.5 秒が 184 MiB だったので、短い走行に使う。

`reset_start`は Isaac Sim で動かしているときに使える(`ros_run.py`が`/reset_pose`を受ける。`loopback:=true`では使えない)。この機能より前に作ったパッケージは、`ros2-pkg`を実行し直す。

## 合成データを rosbag2 にする

`sdg_bag(scene)`は、`agentic-sim-world-gen sdg`(`generate_data`)が書いた画像・深度・ラベルを、ROS 2 の認識ノードで読める bag にする。先に`sdg`を実行しておく(`sdg`には Isaac Sim が要る。`sdg_bag`には要らない)。

| トピック | 型 | 内容 |
|---|---|---|
| `/camera/image_raw` | sensor_msgs/Image(rgb8) | カラー |
| `/camera/depth/image_raw` | sensor_msgs/Image(32FC1) | 深度(m、画像面からの距離。何も無い所は inf) |
| `/camera/camera_info`、`/camera/depth/camera_info` | sensor_msgs/CameraInfo | 歪みなしのピンホール。カラーと深度は同じカメラ |
| `/camera/semantic/image_raw` | sensor_msgs/Image(mono16) | クラス番号。0 はラベルなし。番号は全フレームで同じ |
| `/camera/label_info` | vision_msgs/LabelInfo | クラス番号と名前。最初に 1 件(transient_local) |
| `/camera/detections` | vision_msgs/Detection2DArray | 2D の枠。`class_id`はクラス名、`id`は物体の prim path。壁と床の枠も入る |
| `/tf` | tf2_msgs/TFMessage | `map` → `camera_optical_frame`(カメラの位置と向き) |

![1 フレーム分のカラー画像と 2D の枠、深度、クラスの色分け、全フレームの点を上から見た図](images/ros2_bag.png)

書斎のシーンの bag を読んで描いたもの。左上はカラーと`/camera/detections`の枠、右上は深度、左下はクラス番号、右下は 10 フレームの深度を`/tf`で地図に置いて上から見た点。

- 再生は`ros2 bag play <scene>/sdg/bag --delay 3 --clock`。`--delay`は、受け取る側がつながる前に最初のフレームが流れるのを防ぐ。
- フレームは動画ではなく、別々の場所から撮った画像。1 フレームに 1 つの時刻を付け、間隔は`1/hz`秒(既定 1 秒)。
- 撮らなかった種類(`annotators`から外したもの)のトピックは作らず、結果の`off`に入る。ファイルの無いフレームの番号は`missing`に入る。真下を向いたカメラのフレームは、画像の上の向きが決まらないので飛ばし、`skipped`に入れる。
- 作り直すと前の bag を置き換える。失敗したときは前の bag が残る。`sdg`をやり直すと bag は消える。
- 大きさ: 1280×720 の 10 フレームで 79 MiB。

## トピックがおかしいとき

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

- `robot`は地図の中の実際の位置で、出発点と`/odom`(`/ground_truth/odom`が出ていればそれ)から求める(AMCL や SLAM の推定ではない)。その場所の地図の値(`map`)、地図で説明できない当たりの割合(`scan_off_map`)、当たった光線の割合(`scan_hit`)が入る。
- 地図にある物を光線が通り抜けるのは問題にしない(机の下、開いたドア)。当たりが増えるのも、半分までは問題にしない(閉じたドア、人、鏡)。`optics:=true`では、ガラス越しの建物で`scan_map_mismatch`が出ることがある。
- そのため、0.5 m くらいまでのずれや 20° くらいまでの向きのずれは見逃すことがある。正方形に近い部屋では 90° 回っていても見逃す。`scan_off_map`が 0.2 を超えたら疑う(`scan_hit`が小さいときを除く)。しきい値は小さな部屋の地図 1 枚で決めた。
- 調べなかったことと理由は`notes`に入る(建物で`nav/map.yaml`が無い、当たりが 20 本より少ない、など)。

サーバーとテストの詳しいことは [ros2/README.md](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/ros2/README.md)(英語)。

## テストからワールドを作る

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
